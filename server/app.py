#!/usr/bin/env python3
"""Universal ScreenTime — coordination server.

Small stdlib-only HTTP JSON service for the local network. It keeps the
shared settings and the shared session/daily budget for all devices
(Steam Deck plugin, Android app) and decides when a break or the daily
limit is active.

API (all /api/* need header ``X-ScreenTime-Token`` when a token is set):

  GET  /healthz              -> {"ok": true}
  GET  /api/state            -> snapshot
  POST /api/tick             -> {"device", "session", "seq", "active_s"}
  POST /api/settings         -> partial settings object

A snapshot always contains:
  state ("normal"|"break"|"locked"), server_now, day,
  played_today_s, session_s, session_remaining_s, daily_remaining_s,
  break_until, locked_until, settings
"""

from __future__ import annotations

import datetime
import hmac
import json
import math
import os
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import urlparse

DEFAULT_SETTINGS: Dict[str, Any] = {
    "daily_limit_min": 240,
    "session_min": 20,
    "break_min": 20,
    "warn_sec": 60,
}

SETTING_RANGES = {
    "daily_limit_min": (30, 960),
    "session_min": (5, 120),
    "break_min": (5, 120),
    "warn_sec": (15, 300),
}

MAX_ACTIVE_TICK_S = 7200.0   # an offline client may report up to 2 h at once
MAX_BODY_BYTES = 64 * 1024
DEVICE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

STATE_PATH_DEFAULT = "/data/state.json"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def local_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def next_midnight(ts: float) -> float:
    lt = time.localtime(ts)
    day = datetime.date(lt.tm_year, lt.tm_mon, lt.tm_mday) + datetime.timedelta(days=1)
    return time.mktime((day.year, day.month, day.day, 0, 0, 0, 0, 0, -1))


def clamp_int(raw: Any, lo: int, hi: int, fallback: int) -> int:
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return int(fallback)
    if not math.isfinite(value):
        return int(fallback)
    return int(round(min(float(hi), max(float(lo), value))))


def sanitize_settings(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = dict(DEFAULT_SETTINGS if base is None else base)
    if not isinstance(raw, dict):
        return out
    for key, (lo, hi) in SETTING_RANGES.items():
        if key in raw:
            out[key] = clamp_int(raw[key], lo, hi, int(out.get(key, DEFAULT_SETTINGS[key])))
    return out


def _finite_nonneg(value: Any, fallback: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(number) or number < 0.0:
        return fallback
    return number


def atomic_write_json(path: str, data: Any) -> None:
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, separators=(",", ":"))
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Shared state machine
# --------------------------------------------------------------------------

class Engine:
    """Shared budget: one session timer and one daily counter for all devices."""

    def __init__(self, data: Optional[Dict[str, Any]] = None,
                 now_fn=time.time):
        self._now = now_fn
        self.settings: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.day: str = local_day(self._now())
        self.played_s: float = 0.0
        self.session_s: float = 0.0
        self.last_active_wall: float = 0.0
        self.break_until: float = 0.0
        self.devices: Dict[str, Dict[str, Any]] = {}
        if isinstance(data, dict):
            self.load(data)

    # ---- config ----
    def daily_limit_s(self) -> float:
        return float(self.settings["daily_limit_min"]) * 60.0

    def session_limit_s(self) -> float:
        return float(self.settings["session_min"]) * 60.0

    def break_s(self) -> float:
        return float(self.settings["break_min"]) * 60.0

    # ---- persistence ----
    def load(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        self.settings = sanitize_settings(data.get("settings"))
        current = local_day(self._now())
        self.day = current
        if data.get("day") == current:
            self.played_s = min(_finite_nonneg(data.get("played_s")),
                                7.0 * 24.0 * 3600.0)
            self.session_s = min(_finite_nonneg(data.get("session_s")),
                                 7.0 * 24.0 * 3600.0)
            self.last_active_wall = _finite_nonneg(data.get("last_active_wall"))
            break_until = _finite_nonneg(data.get("break_until"))
            now = self._now()
            self.break_until = (break_until
                                if now < break_until <= now + 24.0 * 3600.0
                                else 0.0)
        else:
            self.played_s = 0.0
            self.session_s = 0.0
            self.last_active_wall = 0.0
            self.break_until = 0.0
        devices: Dict[str, Dict[str, Any]] = {}
        raw_devices = data.get("devices")
        if isinstance(raw_devices, dict):
            for name, entry in raw_devices.items():
                if not isinstance(name, str) or not DEVICE_RE.match(name):
                    continue
                if not isinstance(entry, dict):
                    continue
                session = entry.get("session")
                seq = entry.get("last_seq")
                if not isinstance(session, str) or not SESSION_RE.match(session):
                    continue
                if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
                    seq = -1
                devices[name] = {"session": session, "last_seq": seq}
        self.devices = devices

    def to_state(self) -> Dict[str, Any]:
        return {
            "version": 1,
            "settings": dict(self.settings),
            "day": self.day,
            "played_s": round(self.played_s, 3),
            "session_s": round(self.session_s, 3),
            "last_active_wall": self.last_active_wall,
            "break_until": self.break_until,
            "devices": self.devices,
        }

    # ---- state ----
    def is_locked(self) -> bool:
        return self.played_s > 0 and self.played_s >= self.daily_limit_s()

    def _start_break(self, now: float) -> None:
        self.break_until = now + self.break_s()
        self.session_s = 0.0
        self.last_active_wall = now

    def _roll(self, now: float) -> None:
        day = local_day(now)
        if day != self.day:
            self.day = day
            self.played_s = 0.0
            self.session_s = 0.0
            self.last_active_wall = 0.0
        if self.break_until and now >= self.break_until:
            self.break_until = 0.0
            self.session_s = 0.0
        if (not self.break_until and not self.is_locked()
                and self.session_s > 0.0 and self.last_active_wall > 0.0
                and (now - self.last_active_wall) >= self.break_s()):
            # A gap as long as a break counts as a completed break.
            self.session_s = 0.0
        if (not self.break_until and not self.is_locked()
                and self.session_s > 0.0
                and self.session_s >= self.session_limit_s()):
            # Settings were lowered below the current session usage.
            self._start_break(now)

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        if now is None:
            now = self._now()
        self._roll(now)
        if self.is_locked():
            state = "locked"
            locked_until = next_midnight(now)
            break_until = 0.0
        elif self.break_until > now:
            state = "break"
            locked_until = 0.0
            break_until = self.break_until
        else:
            state = "normal"
            locked_until = 0.0
            break_until = 0.0
        return {
            "ok": True,
            "state": state,
            "day": self.day,
            "server_now": round(now, 3),
            "played_today_s": round(self.played_s, 3),
            "session_s": round(self.session_s, 3),
            "session_remaining_s": round(max(0.0, self.session_limit_s() - self.session_s), 3),
            "daily_remaining_s": round(max(0.0, self.daily_limit_s() - self.played_s), 3),
            "last_active_wall": round(self.last_active_wall, 3),
            "break_until": round(break_until, 3),
            "locked_until": round(locked_until, 3),
            "settings": dict(self.settings),
        }

    def tick(self, device: str, session: str, seq: int,
             active_s: float, now: Optional[float] = None) -> Dict[str, Any]:
        if now is None:
            now = self._now()
        if not isinstance(device, str) or not DEVICE_RE.match(device):
            raise ValueError("invalid device")
        if not isinstance(session, str) or not SESSION_RE.match(session):
            raise ValueError("invalid session")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise ValueError("invalid seq")
        active = min(_finite_nonneg(active_s), MAX_ACTIVE_TICK_S)

        self._roll(now)
        entry = self.devices.get(device)
        if entry is not None and entry.get("session") == session:
            if seq <= entry.get("last_seq", -1):
                return self.snapshot(now)  # duplicate retry, ignore
            entry["last_seq"] = seq
        else:
            self.devices[device] = {"session": session, "last_seq": seq}

        if active > 0.0 and not self.break_until and not self.is_locked():
            self.session_s += active
            self.played_s += active
            self.last_active_wall = now

        self._roll(now)
        if self.is_locked():
            self.break_until = 0.0
            self.session_s = 0.0
        return self.snapshot(now)

    def set_settings(self, patch: Any, now: Optional[float] = None) -> Dict[str, Any]:
        if now is None:
            now = self._now()
        if not isinstance(patch, dict):
            raise ValueError("invalid settings")
        self._roll(now)
        self.settings = sanitize_settings(patch, base=self.settings)
        self._roll(now)
        return self.snapshot(now)


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

class Store:
    """Engine + persistence + lock; one instance per server process."""

    def __init__(self, state_path: Optional[str], token: str,
                 now_fn=time.time):
        self.state_path = state_path
        self.token = token
        self.lock = threading.Lock()
        data = None
        if state_path:
            try:
                with open(state_path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                data = None
        self.engine = Engine(data, now_fn=now_fn)

    def _save(self) -> None:
        if not self.state_path:
            return
        try:
            atomic_write_json(self.state_path, self.engine.to_state())
        except OSError as exc:
            print(f"[screentime-server] could not save state: {exc}", flush=True)

    def check_token(self, provided: Optional[str]) -> bool:
        if not self.token:
            return True
        if not isinstance(provided, str):
            return False
        return hmac.compare_digest(provided, self.token)

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return self.engine.snapshot()

    def tick(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            result = self.engine.tick(
                payload.get("device"),
                payload.get("session"),
                payload.get("seq"),
                payload.get("active_s", 0.0),
            )
            self._save()
            return result

    def set_settings(self, patch: Any) -> Dict[str, Any]:
        with self.lock:
            result = self.engine.set_settings(patch)
            self._save()
            return result


class Handler(BaseHTTPRequestHandler):
    server_version = "UniversalScreenTime/1.0"
    protocol_version = "HTTP/1.1"
    store: Store = None  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep logs compact and without query strings.
        print("[screentime-server] " + fmt % args, flush=True)

    # ---- helpers ----
    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400:
            # Avoid keep-alive desync when an error response was sent without
            # draining a request body.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": message})

    def _authorized(self) -> bool:
        provided = self.headers.get("X-ScreenTime-Token", "")
        if self.store.check_token(provided):
            return True
        self._error(401, "unauthorized")
        return False

    def _read_json(self) -> Optional[Dict[str, Any]]:
        if self.headers.get("Transfer-Encoding"):
            self._error(411, "content-length required")
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._error(413 if length > MAX_BODY_BYTES else 400, "bad content length")
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            self._error(400, "invalid json")
            return None
        if not isinstance(data, dict):
            self._error(400, "json object expected")
            return None
        return data

    # ---- routes ----
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            self._send_json(200, {"ok": True, "service": "universal-screentime"})
            return
        if path == "/api/state":
            if not self._authorized():
                return
            self._send_json(200, self.store.snapshot())
            return
        self._error(404, "not found")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in ("/api/tick", "/api/settings"):
            self._error(404, "not found")
            return
        if not self._authorized():
            return
        payload = self._read_json()
        if payload is None:
            return
        try:
            if path == "/api/tick":
                result = self.store.tick(payload)
            else:
                result = self.store.set_settings(payload)
        except ValueError as exc:
            self._error(400, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - keep server alive
            print(f"[screentime-server] internal error: {exc}", flush=True)
            self._error(500, "internal error")
            return
        self._send_json(200, result)


def make_server(host: str, port: int, store: Store) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    host = os.environ.get("SCREENTIME_HOST", "0.0.0.0")
    port = int(os.environ.get("SCREENTIME_PORT", "8787"))
    token = os.environ.get("SCREENTIME_TOKEN", "").strip()
    state_path = os.environ.get("SCREENTIME_STATE", STATE_PATH_DEFAULT)
    if not token:
        print("[screentime-server] WARNING: SCREENTIME_TOKEN is empty, "
              "API is unauthenticated", flush=True)
    store = Store(state_path or None, token)
    server = make_server(host, port, store)

    def _stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f"[screentime-server] listening on http://{host}:{port} "
          f"(state: {state_path}, auth: {'on' if token else 'off'})", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
