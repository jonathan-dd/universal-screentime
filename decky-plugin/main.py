"""Universal ScreenTime v3 — Decky plugin backend.

The Deck plugin is a thin, server-coordinated client:

* Time is only counted while a Steam-launched game is running (detected in
  the kernel from /proc; independent of the Steam UI).
* Active seconds are reported to the local coordination server
  (``POST /api/tick``). The server owns the shared daily budget, the global
  session timer, forced breaks and the daily lock, and syncs the settings
  with the Android app.
* Enforcement locally: a shared break suspends the Deck (only while a game
  is running or was running when the break started); reaching the daily
  limit locks the whole device until midnight. No RTC wake alarm.
* If the server is unreachable, a local mirror of the shared state keeps
  enforcing and the active seconds are sent once the server is back.
"""

import asyncio
import base64
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import signal
import ssl
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any, Dict, List, Optional

import decky

PLUGIN_ID = "screentime"
TICK_S = 1.0
MAX_TICK_DELTA_S = 5.0
REPORT_INTERVAL_S = 2.0
MAX_PENDING_ACTIVE_S = 7200.0
GRACE_S = 4.0            # awake time before a forced suspend (toast readable)
SUSPEND_RETRY_S = 20.0   # backoff when systemctl suspend fails
PERSIST_INTERVAL_S = 5.0
SYSTEMCTL_TIMEOUT_S = 60.0  # awake time only (loop clock is monotonic)

SYSTEMCTL = shutil.which("systemctl") or "/usr/bin/systemctl"

UPDATE_REPO = "jonathan-dd/universal-screentime"
UPDATE_ASSET_NAME = "ScreenTime-decky.zip"
UPDATE_CHECK_URL = "https://api.github.com/repos/%s/releases/latest" % UPDATE_REPO
UPDATE_CHECK_TTL_S = 60.0
UPDATE_HTTP_TIMEOUT_S = 8.0
UPDATE_DOWNLOAD_TIMEOUT_S = 60.0
_VERSION_RE = re.compile(r"^\s*[vV]?(\d+)\.(\d+)\.(\d+)")

DEFAULT_SERVER_URL = "http://192.168.2.194:8787"
DEFAULT_LOCAL_SETTINGS: Dict[str, Any] = {
    "enabled": True,
    "server_url": DEFAULT_SERVER_URL,
    "token": "",
}
DEFAULT_LIMITS: Dict[str, int] = {
    "daily_limit_min": 240,
    "session_min": 20,
    "break_min": 20,
    "warn_sec": 60,
}
LIMIT_RANGES = {
    "daily_limit_min": (30, 960),
    "session_min": (5, 120),
    "break_min": (5, 120),
    "warn_sec": (15, 300),
}

PIN_MIN_LEN = 4
PIN_MAX_LEN = 6
PIN_ITERATIONS = 100_000
UNLOCK_WINDOW_S = 600.0
MAX_FAILED_UNLOCK = 5
LOCKOUT_S = 60.0


# --------------------------------------------------------------------------
# Small helpers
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


def sanitize_limits(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    out: Dict[str, int] = dict(DEFAULT_LIMITS if base is None else base)
    if not isinstance(raw, dict):
        return out
    for key, (lo, hi) in LIMIT_RANGES.items():
        if key in raw:
            out[key] = clamp_int(raw[key], lo, hi, int(out.get(key, DEFAULT_LIMITS[key])))
    return out


def sanitize_local_settings(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = dict(DEFAULT_LOCAL_SETTINGS if base is None else base)
    if not isinstance(raw, dict):
        return out
    if "enabled" in raw:
        value = raw["enabled"]
        if isinstance(value, bool):
            out["enabled"] = value
        elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
            out["enabled"] = value.strip().lower() == "true"
    if "server_url" in raw and isinstance(raw["server_url"], str):
        url = raw["server_url"].strip()
        if url.startswith("http://") or url.startswith("https://"):
            out["server_url"] = url.rstrip("/")
    if "token" in raw and isinstance(raw["token"], str):
        out["token"] = raw["token"].strip()
    return out


def _finite_nonneg(value: Any, fallback: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(number) or number < 0.0:
        return fallback
    return number


def atomic_write_json(path: str, data: Any) -> bool:
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)
        return True
    except OSError:
        decky.logger.exception("ScreenTime: could not write %s", path)
        return False


def read_json(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------
# Self-update helpers (GitHub releases + Decky Loader installer)
# --------------------------------------------------------------------------

def parse_version(text: Any) -> Optional[tuple]:
    match = _VERSION_RE.match(str(text or ""))
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def is_newer_version(latest: Any, current: Any) -> bool:
    latest_v = parse_version(latest)
    current_v = parse_version(current)
    if latest_v is None or current_v is None:
        return False
    return latest_v > current_v


_SSL_CONTEXT: Optional[ssl.SSLContext] = None


def _ca_bundle_candidates() -> List[str]:
    candidates: List[str] = []
    for env_name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        value = os.environ.get(env_name, "").strip()
        if value:
            candidates.append(value)
    candidates.append(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "cacert.pem"))
    try:
        import certifi  # type: ignore
        candidates.append(certifi.where())
    except Exception:
        pass
    default_paths = ssl.get_default_verify_paths()
    if default_paths.cafile:
        candidates.append(default_paths.cafile)
    if default_paths.capath:
        candidates.append(default_paths.capath)
    candidates.extend([
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/ssl/cert.pem",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ca-certificates/extracted/tls-ca-bundle.pem",
    ])
    return candidates


def _ssl_context() -> ssl.SSLContext:
    """TLS context that works inside Decky's Python (bundled CA bundle)."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is not None:
        return _SSL_CONTEXT
    for candidate in _ca_bundle_candidates():
        try:
            if candidate and os.path.isfile(candidate):
                _SSL_CONTEXT = ssl.create_default_context(cafile=candidate)
                return _SSL_CONTEXT
        except (OSError, ssl.SSLError):
            continue
    _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def http_get_bytes(url: str, timeout: float = UPDATE_HTTP_TIMEOUT_S) -> bytes:
    request = urllib.request.Request(url, headers={
        "User-Agent": "UniversalScreenTime-Decky",
        "Accept": "application/vnd.github+json, application/json",
    })
    with urllib.request.urlopen(request, timeout=timeout,
                                context=_ssl_context()) as response:
        return response.read()


def download_file(url: str, destination: str,
                  timeout: float = UPDATE_DOWNLOAD_TIMEOUT_S) -> str:
    request = urllib.request.Request(url, headers={
        "User-Agent": "UniversalScreenTime-Decky",
        "Accept": "application/octet-stream",
    })
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=timeout,
                                context=_ssl_context()) as response, \
            open(destination, "wb") as handle:
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            handle.write(chunk)
    return digest.hexdigest()


def inspect_update_zip(path: str, expected_version: Optional[str] = None) -> Dict[str, Any]:
    result: Dict[str, Any] = {"ok": False, "version": "", "error": ""}
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            for name in names:
                normalized = name.replace("\\", "/")
                if normalized.startswith("/") or ".." in normalized.split("/"):
                    result["error"] = "ZIP enthält ungültige Pfade"
                    return result
            plugin_jsons = [n for n in names
                            if n.count("/") == 1 and n.endswith("/plugin.json")]
            if len(plugin_jsons) != 1:
                result["error"] = "ZIP enthält kein gültiges Plugin"
                return result
            plugin_json = json.loads(archive.read(plugin_jsons[0]).decode("utf-8"))
            if not isinstance(plugin_json, dict) or plugin_json.get("name") != "ScreenTime":
                result["error"] = "ZIP ist nicht für ScreenTime"
                return result
            folder = plugin_jsons[0].rsplit("/", 1)[0]
            if (folder + "/main.py") not in names:
                result["error"] = "ZIP enthält kein main.py"
                return result
            version = str(plugin_json.get("version", ""))
            if expected_version and version != expected_version:
                result["error"] = "ZIP-Version %s passt nicht zu %s" % (
                    version or "?", expected_version)
                return result
            result["ok"] = True
            result["version"] = version
            return result
    except (OSError, zipfile.BadZipFile, ValueError, KeyError) as exc:
        result["error"] = "ZIP unlesbar (%s)" % str(exc)[:80]
        return result


# --------------------------------------------------------------------------
# Game detection (kernel based, independent of the Steam UI)
# --------------------------------------------------------------------------

class GameDetector:
    """Detects a running Steam-launched game from /proc."""

    _SCOPE_RE = re.compile(rb"app-steam-app(\d+)-")
    _APPID_ARG_RE = re.compile(rb"^AppId=(\d+)$")

    def __init__(self, proc_root: str = "/proc", idle_interval_s: float = 2.0,
                 mono_fn=time.monotonic):
        self.proc_root = proc_root
        self.idle_interval_s = idle_interval_s
        self._mono = mono_fn
        self._cache: Optional[Dict[str, Any]] = None
        self._next_scan_mono = 0.0

    def detect(self) -> Optional[str]:
        if self._cache and self._still_alive(self._cache):
            return self._cache["appid"]
        self._cache = None
        now_mono = self._mono()
        if now_mono < self._next_scan_mono:
            return None
        found = self._scan_scopes() or self._scan_reapers()
        if found:
            self._cache = found
            self._next_scan_mono = 0.0
            return found["appid"]
        self._next_scan_mono = now_mono + self.idle_interval_s
        return None

    def _still_alive(self, cached: Dict[str, Any]) -> bool:
        pid = cached["pid"]
        try:
            if cached["source"] == "scope":
                with open(os.path.join(self.proc_root, str(pid), "cgroup"), "rb") as handle:
                    data = handle.read()
                match = self._SCOPE_RE.search(data)
                return bool(match and match.group(1).decode() == cached["appid"])
            with open(os.path.join(self.proc_root, str(pid), "cmdline"), "rb") as handle:
                data = handle.read()
            return self._reaper_appid(data) == cached["appid"]
        except OSError:
            return False

    @staticmethod
    def _pid_dirs(proc_root: str) -> List[str]:
        try:
            entries = list(os.scandir(proc_root))
        except OSError:
            return []
        return [entry.path for entry in entries if entry.name.isdigit()]

    def _scan_scopes(self) -> Optional[Dict[str, Any]]:
        for pid_dir in self._pid_dirs(self.proc_root):
            try:
                with open(os.path.join(pid_dir, "cgroup"), "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            match = self._SCOPE_RE.search(data)
            if not match:
                continue
            appid = match.group(1).decode()
            if appid in ("0", "1"):
                continue
            return {"appid": appid, "pid": os.path.basename(pid_dir), "source": "scope"}
        return None

    def _scan_reapers(self) -> Optional[Dict[str, Any]]:
        for pid_dir in self._pid_dirs(self.proc_root):
            try:
                with open(os.path.join(pid_dir, "cmdline"), "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            appid = self._reaper_appid(data)
            if appid and appid not in ("0", "1"):
                return {"appid": appid, "pid": os.path.basename(pid_dir), "source": "reaper"}
        return None

    @classmethod
    def _reaper_appid(cls, cmdline: bytes) -> Optional[str]:
        if not cmdline:
            return None
        argv = cmdline.split(b"\x00")
        if not argv or os.path.basename(argv[0]) != b"reaper":
            return None
        for arg in argv[1:]:
            match = cls._APPID_ARG_RE.match(arg)
            if match:
                return match.group(1).decode()
        return None


# --------------------------------------------------------------------------
# PIN protection (local to the Deck UI)
# --------------------------------------------------------------------------

class PinManager:
    def __init__(self, path: str, now_fn=time.time):
        self.path = path
        self._now = now_fn
        self.unlocked_until = 0.0
        self.failed = 0
        self.lockout_until = 0.0

    @staticmethod
    def valid_pin(pin: Any) -> bool:
        return isinstance(pin, str) and re.fullmatch(r"[0-9]{4,6}", pin) is not None

    def _load(self) -> Optional[Dict[str, Any]]:
        data = read_json(self.path)
        if not isinstance(data, dict):
            return None
        if not data.get("salt_b64") or not data.get("hash_b64"):
            return None
        return data

    def _hash(self, pin: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS)

    def _record(self, pin: str) -> Dict[str, Any]:
        salt = os.urandom(16)
        return {
            "salt_b64": base64.b64encode(salt).decode("ascii"),
            "hash_b64": base64.b64encode(self._hash(pin, salt)).decode("ascii"),
            "iterations": PIN_ITERATIONS,
            "created_at": self._now(),
        }

    def _write(self, record: Dict[str, Any]) -> bool:
        return atomic_write_json(self.path, record)

    def has_pin(self) -> bool:
        return self._load() is not None

    def unlocked(self) -> bool:
        return self._now() < self.unlocked_until

    def can_change(self) -> bool:
        return (not self.has_pin()) or self.unlocked()

    def touch(self) -> None:
        if self.has_pin() and self.unlocked():
            self.unlocked_until = self._now() + UNLOCK_WINDOW_S

    def setup(self, pin: Any) -> bool:
        if self.has_pin() or not self.valid_pin(pin):
            return False
        if not self._write(self._record(pin)):
            return False
        self.unlocked_until = self._now() + UNLOCK_WINDOW_S
        return True

    def verify(self, pin: Any) -> bool:
        if not isinstance(pin, str):
            return False
        record = self._load()
        if record is None:
            return False
        try:
            salt = base64.b64decode(record["salt_b64"])
            expected = base64.b64decode(record["hash_b64"])
        except (KeyError, TypeError, ValueError):
            return False
        return hmac.compare_digest(self._hash(pin, salt), expected)

    def unlock(self, pin: Any) -> bool:
        now = self._now()
        if now < self.lockout_until:
            return False
        if not self.verify(pin):
            self.failed += 1
            if self.failed >= MAX_FAILED_UNLOCK:
                self.lockout_until = now + LOCKOUT_S
                self.failed = 0
            return False
        self.failed = 0
        self.unlocked_until = now + UNLOCK_WINDOW_S
        return True

    def lock(self) -> None:
        self.unlocked_until = 0.0

    def change(self, new_pin: Any) -> bool:
        if not self.has_pin() or not self.unlocked() or not self.valid_pin(new_pin):
            return False
        if not self._write(self._record(new_pin)):
            return False
        self.touch()
        return True

    def remove(self) -> bool:
        if not self.has_pin() or not self.unlocked():
            return False
        try:
            os.remove(self.path)
        except OSError:
            decky.logger.exception("ScreenTime: could not remove PIN file")
            return False
        self.locked_reset()
        return True

    def locked_reset(self) -> None:
        self.unlocked_until = 0.0
        self.failed = 0
        self.lockout_until = 0.0

    def status(self) -> Dict[str, Any]:
        now = self._now()
        return {
            "pin_set": self.has_pin(),
            "unlocked": self.unlocked(),
            "lockout_remaining_s": round(max(0.0, self.lockout_until - now), 1),
        }


# --------------------------------------------------------------------------
# Local mirror of the server's shared state machine
# --------------------------------------------------------------------------

class Mirror:
    """Mirrors the server state locally (timestamps converted to local clock)."""

    def __init__(self) -> None:
        self.day: str = ""
        self.played_s: float = 0.0
        self.session_s: float = 0.0
        self.last_active_wall: float = 0.0
        self.break_until: float = 0.0
        self.settings: Dict[str, int] = dict(DEFAULT_LIMITS)

    def daily_limit_s(self) -> float:
        return float(self.settings["daily_limit_min"]) * 60.0

    def session_limit_s(self) -> float:
        return float(self.settings["session_min"]) * 60.0

    def break_s(self) -> float:
        return float(self.settings["break_min"]) * 60.0

    def is_locked(self) -> bool:
        return self.played_s > 0 and self.played_s >= self.daily_limit_s()

    def roll(self, now: float) -> None:
        day = local_day(now)
        if day != self.day:
            self.day = day
            self.played_s = 0.0
            self.session_s = 0.0
            self.last_active_wall = 0.0
        if self.break_until > 0 and now >= self.break_until:
            self.break_until = 0.0
            self.session_s = 0.0
        if (self.break_until <= 0 and not self.is_locked()
                and self.session_s > 0 and self.last_active_wall > 0
                and (now - self.last_active_wall) >= self.break_s()):
            self.session_s = 0.0
        if (self.break_until <= 0 and not self.is_locked()
                and self.session_s > 0
                and self.session_s >= self.session_limit_s()):
            self.break_until = now + self.break_s()
            self.session_s = 0.0
            self.last_active_wall = now
        if self.is_locked():
            self.break_until = 0.0
            self.session_s = 0.0

    def state(self, now: float) -> str:
        self.roll(now)
        if self.is_locked():
            return "locked"
        if self.break_until > now:
            return "break"
        return "normal"

    def apply_active(self, active_s: float, now: float) -> str:
        self.roll(now)
        if self.state(now) == "normal" and active_s > 0:
            self.session_s += active_s
            self.played_s += active_s
            self.last_active_wall = now
        self.roll(now)
        return self.state(now)

    def from_snapshot(self, snap: Any, local_now: float) -> None:
        if not isinstance(snap, dict):
            return
        try:
            server_now = _finite_nonneg(snap.get("server_now"))
            offset = server_now - local_now if server_now > 0 else 0.0
            day = snap.get("day")
            if isinstance(day, str) and day:
                self.day = day
            elif not self.day:
                self.day = local_day(local_now)
            self.played_s = min(_finite_nonneg(snap.get("played_today_s")),
                                7.0 * 24.0 * 3600.0)
            self.session_s = min(_finite_nonneg(snap.get("session_s")),
                                 7.0 * 24.0 * 3600.0)
            last_active = _finite_nonneg(snap.get("last_active_wall"))
            self.last_active_wall = max(0.0, last_active - offset) if last_active > 0 else 0.0
            break_until = _finite_nonneg(snap.get("break_until"))
            self.break_until = max(0.0, break_until - offset) if break_until > 0 else 0.0
            self.settings = sanitize_limits(snap.get("settings"))
            self.roll(local_now)
        except Exception:
            decky.logger.exception("ScreenTime: could not apply snapshot")

    def session_remaining(self, now: float) -> float:
        self.roll(now)
        return max(0.0, self.session_limit_s() - self.session_s)

    def daily_remaining(self, now: float) -> float:
        self.roll(now)
        return max(0.0, self.daily_limit_s() - self.played_s)

    def break_remaining(self, now: float) -> float:
        return max(0.0, self.break_until - now)

    def locked_remaining(self, now: float) -> float:
        return max(0.0, next_midnight(now) - now)


# --------------------------------------------------------------------------
# Server client
# --------------------------------------------------------------------------

class ServerError(Exception):
    pass


class HttpServerClient:
    """Blocking HTTP client; async wrappers run requests in a thread."""

    def __init__(self, timeout: float = 4.0):
        self.timeout = timeout

    def _request_sync(self, method: str, base_url: str, token: str,
                      path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = (base_url or "").strip().rstrip("/")
        if not base:
            raise ServerError("Server-URL fehlt")
        url = base + path
        data = None
        headers = {"Accept": "application/json"}
        if token:
            headers["X-ScreenTime-Token"] = token
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            message = "HTTP %s" % exc.code
            try:
                err_body = json.loads(exc.read().decode("utf-8", "replace"))
                if isinstance(err_body, dict) and err_body.get("error"):
                    message = str(err_body["error"])
            except Exception:
                pass
            if exc.code == 401:
                message = "Token falsch"
            raise ServerError(message)
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ServerError("nicht erreichbar (%s)" % reason)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ServerError("ungültige Antwort")
        if not isinstance(parsed, dict):
            raise ServerError("ungültige Antwort")
        return parsed

    async def tick(self, base_url: str, token: str, device: str,
                   session: str, seq: int, active_s: float) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._request_sync, "POST", base_url, token, "/api/tick",
            {"device": device, "session": session, "seq": seq, "active_s": active_s})

    async def set_settings(self, base_url: str, token: str,
                           patch: Dict[str, Any]) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._request_sync, "POST", base_url, token, "/api/settings", patch)

    async def get_state(self, base_url: str, token: str) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._request_sync, "GET", base_url, token, "/api/state", None)


# --------------------------------------------------------------------------
# Decky plugin bridge
# --------------------------------------------------------------------------

class Plugin:
    def __init__(self) -> None:
        self.settings: Dict[str, Any] = dict(DEFAULT_LOCAL_SETTINGS)
        self.mirror = Mirror()
        self.pin: Optional[PinManager] = None
        self.detector = GameDetector()
        self.client = HttpServerClient()
        self._now = time.time
        self._mono = time.monotonic
        self._task: Optional[asyncio.Task] = None
        self._suspend_task: Optional[asyncio.Task] = None
        self._report_task: Optional[asyncio.Task] = None
        self._suspend_in_flight = False
        self._suspend_retry_at = 0.0
        self._arm_kind: Optional[str] = None
        self._arm_at = 0.0
        self._last_persist_wall = 0.0
        self._last_suspend_error = ""
        self._game_appid: Optional[str] = None
        self._last_mono: Optional[float] = None
        self._session_id: str = uuid.uuid4().hex
        self._next_seq: int = 1
        self._pending_active_s: float = 0.0
        self._report_inflight: bool = False
        self._last_report_wall: float = 0.0
        self._server_error: str = ""
        self._last_contact_wall: float = 0.0
        self._last_snapshot: Optional[Dict[str, Any]] = None
        self._last_snapshot_local_ms: int = 0
        self._last_state_name: str = "normal"
        self._session_warned: bool = False
        self._daily_warned: bool = False
        self._plugin_version: str = self._read_plugin_version()
        self._update_cache: Optional[Dict[str, Any]] = None
        self._update_cache_at: float = 0.0

    # ---- paths ----
    @staticmethod
    def _ensure_dir(path: str) -> str:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path

    def _settings_dir(self) -> str:
        base = getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", "") or os.path.join(
            getattr(decky, "DECKY_HOME", "/tmp"), "settings", PLUGIN_ID)
        return self._ensure_dir(base)

    def _runtime_dir(self) -> str:
        base = getattr(decky, "DECKY_PLUGIN_RUNTIME_DIR", "") or os.path.join(
            getattr(decky, "DECKY_HOME", "/tmp"), "data", PLUGIN_ID)
        return self._ensure_dir(base)

    def _settings_path(self) -> str:
        return os.path.join(self._settings_dir(), "settings.json")

    def _state_path(self) -> str:
        return os.path.join(self._runtime_dir(), "state.json")

    def _pin_path(self) -> str:
        return os.path.join(self._settings_dir(), "pin.json")

    def _plugin_dir(self) -> str:
        configured = getattr(decky, "DECKY_PLUGIN_DIR", "")
        return configured or os.path.dirname(os.path.abspath(__file__))

    def _read_plugin_version(self) -> str:
        data = read_json(os.path.join(self._plugin_dir(), "plugin.json"))
        if isinstance(data, dict) and data.get("version"):
            return str(data["version"])
        return "0.0.0"

    # ---- persistence ----
    def _load_settings(self) -> None:
        raw = read_json(self._settings_path())
        self.settings = sanitize_local_settings(raw)
        atomic_write_json(self._settings_path(), self.settings)

    def _save_settings(self) -> None:
        atomic_write_json(self._settings_path(), self.settings)

    def _load_state(self) -> None:
        data = read_json(self._state_path())
        if not isinstance(data, dict):
            return
        snap = data.get("snapshot")
        local_ms = data.get("local_ms")
        if isinstance(snap, dict) and isinstance(local_ms, (int, float)) and local_ms > 0:
            self.mirror.from_snapshot(snap, float(local_ms) / 1000.0)
            self._last_snapshot = snap
            self._last_snapshot_local_ms = int(local_ms)

    def _persist_state(self) -> None:
        data: Dict[str, Any] = {
            "snapshot": self._last_snapshot,
            "local_ms": self._last_snapshot_local_ms,
        }
        atomic_write_json(self._state_path(), data)

    def _maybe_persist(self, now: float, force: bool = False) -> None:
        if force or (now - self._last_persist_wall) >= PERSIST_INTERVAL_S:
            self._persist_state()
            self._last_persist_wall = now

    # ---- toasts ----
    async def _emit_toast(self, title: str, body: str) -> None:
        try:
            await decky.emit("screentime:toast", {"title": title, "body": body})
        except Exception:
            decky.logger.exception("ScreenTime: could not emit toast")

    # ---- suspend enforcement ----
    async def _enforce(self, kind: str, remaining_s: float, now: float) -> None:
        if self._suspend_in_flight:
            return
        if now < self._suspend_retry_at:
            return
        if self._arm_kind != kind:
            self._arm_kind = kind
            self._arm_at = now + GRACE_S
            if kind == "break":
                mins = max(1, int(math.ceil(remaining_s / 60.0)))
                await self._emit_toast(
                    "ScreenTime", f"Pause: {mins} Min. — Gerät wird gesperrt.")
            else:
                await self._emit_toast(
                    "ScreenTime", "Tageslimit erreicht — gesperrt bis 0:00.")
        if now >= self._arm_at and self._suspend_task is None:
            self._suspend_task = asyncio.create_task(self._suspend_once())

    async def _run_systemctl(self, args: List[str]) -> tuple:
        try:
            proc = await asyncio.create_subprocess_exec(
                SYSTEMCTL, *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except Exception as exc:  # noqa: BLE001
            return None, str(exc)[:200]
        try:
            try:
                _, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=SYSTEMCTL_TIMEOUT_S)
            except asyncio.TimeoutError:
                return None, (f"systemctl {' '.join(args)} timed out after "
                              f"{SYSTEMCTL_TIMEOUT_S:.0f}s")
            err = (stderr or b"").decode("utf-8", "replace").strip()[:200]
            return proc.returncode, err
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except BaseException:  # noqa: BLE001 - cleanup only
                    pass

    async def _suspend_once(self) -> None:
        self._suspend_in_flight = True
        self._arm_kind = None
        self._arm_at = 0.0
        t0_wall = self._now()
        t0_mono = self._mono()
        rc: Optional[int] = None
        err = ""
        try:
            try:
                rc, err = await self._run_systemctl(["suspend"])
                if rc is not None and rc != 0:
                    rc2, err2 = await self._run_systemctl(["suspend", "-i"])
                    if rc2 == 0:
                        rc, err = rc2, err2
                    else:
                        err = (err or err2 or "systemctl suspend failed")[:200]
            except Exception as exc:  # noqa: BLE001
                err = str(exc)[:200]
            t1_wall = self._now()
            t1_mono = self._mono()
            slept = ((t1_wall - t0_wall) - (t1_mono - t0_mono)) > 5.0
            if rc == 0:
                self._suspend_retry_at = 0.0
                self._last_suspend_error = ""
                decky.logger.info(
                    "ScreenTime: suspend returned after %.0f s (slept=%s).",
                    t1_wall - t0_wall, slept)
            else:
                self._suspend_retry_at = self._now() + SUSPEND_RETRY_S
                self._last_suspend_error = err or f"suspend rc={rc}"
                decky.logger.warning("ScreenTime: suspend failed (%s); retry in %.0f s.",
                                     self._last_suspend_error, SUSPEND_RETRY_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            decky.logger.exception("ScreenTime: suspend task failed")
            self._suspend_retry_at = self._now() + SUSPEND_RETRY_S
            self._last_suspend_error = "interner Fehler beim Suspend"
        finally:
            self._suspend_in_flight = False
            self._suspend_task = None
            self._maybe_persist(self._now(), force=True)

    # ---- server sync ----
    async def _report_tick(self) -> None:
        if not self.settings.get("token") or not self.settings.get("server_url"):
            return
        seq = self._next_seq
        active = min(self._pending_active_s, MAX_PENDING_ACTIVE_S)
        self._report_inflight = True
        try:
            snap = await self.client.tick(
                self.settings["server_url"], self.settings["token"],
                "deck", self._session_id, seq, active)
        except Exception as exc:  # noqa: BLE001
            self._server_error = str(exc)[:160]
            self._report_inflight = False
            return
        now = self._now()
        self.mirror.from_snapshot(snap, now)
        self._pending_active_s = max(0.0, self._pending_active_s - active)
        if self._pending_active_s > 0:
            self.mirror.apply_active(self._pending_active_s, now)
        self._next_seq = seq + 1
        self._last_snapshot = snap
        self._last_snapshot_local_ms = int(now * 1000)
        self._server_error = ""
        self._last_contact_wall = now
        self._report_inflight = False
        self._maybe_persist(now, force=True)

    async def _tick_once(self) -> None:
        now_wall = self._now()
        now_mono = self._mono()
        if self._last_mono is None:
            delta = 0.0
        else:
            delta = max(0.0, min(now_mono - self._last_mono, MAX_TICK_DELTA_S))
        self._last_mono = now_mono

        enabled = bool(self.settings.get("enabled", True))
        appid = self.detector.detect() if enabled else None
        self._game_appid = appid

        if not enabled:
            self._arm_kind = None
            self._arm_at = 0.0
            self._last_suspend_error = ""
            self._last_state_name = "normal"
            self._maybe_persist(now_wall, force=False)
            return

        self.mirror.roll(now_wall)
        state = self.mirror.state(now_wall)
        if appid is not None and state == "normal":
            state = self.mirror.apply_active(delta, now_wall)
            self._pending_active_s = min(
                MAX_PENDING_ACTIVE_S, self._pending_active_s + delta)

        warn_sec = float(self.mirror.settings["warn_sec"])
        session_rem = self.mirror.session_remaining(now_wall)
        daily_rem = self.mirror.daily_remaining(now_wall)

        # Warnings.
        if state != "normal":
            self._session_warned = False
            self._daily_warned = False
        else:
            if session_rem > warn_sec + 0.5:
                self._session_warned = False
            if daily_rem > warn_sec + 0.5:
                self._daily_warned = False
            if appid is not None and not self._session_warned and 0 < session_rem <= warn_sec:
                self._session_warned = True
                if session_rem >= 60:
                    body = f"Pause in {max(1, int(math.ceil(session_rem / 60.0)))} Min."
                else:
                    body = f"Pause in {max(1, int(math.ceil(session_rem)))} Sekunden."
                await self._emit_toast("ScreenTime", body)
            if appid is not None and not self._daily_warned and 0 < daily_rem <= warn_sec:
                self._daily_warned = True
                mins = max(1, int(math.ceil(daily_rem / 60.0)))
                await self._emit_toast("ScreenTime", f"Tageslimit fast erreicht — noch {mins} Min.")

        # Enforcement. A shared break only suspends the Deck while a game is
        # actually running; closing the game before/at the break leaves the
        # Steam UI usable.
        if state == "break":
            if appid is not None:
                await self._enforce("break", self.mirror.break_remaining(now_wall), now_wall)
            else:
                self._arm_kind = None
                self._arm_at = 0.0
        elif state == "locked":
            await self._enforce("locked", self.mirror.locked_remaining(now_wall), now_wall)
        else:
            self._arm_kind = None
            self._arm_at = 0.0
            self._last_suspend_error = ""
        self._last_state_name = state

        # Report active time / heartbeat.
        if (not self._report_inflight
                and self.settings.get("token")
                and (now_wall - self._last_report_wall) >= REPORT_INTERVAL_S):
            self._last_report_wall = now_wall
            self._report_task = asyncio.create_task(self._report_tick())

        self._maybe_persist(now_wall, force=False)

    async def _loop(self) -> None:
        while True:
            try:
                await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("ScreenTime: tick failed")
            await asyncio.sleep(TICK_S)

    async def _main(self) -> None:
        self._load_settings()
        self._load_state()
        self.pin = PinManager(self._pin_path(), now_fn=self._now)
        self._plugin_version = self._read_plugin_version()
        self._suspend_in_flight = False
        self._suspend_task = None
        self._report_task = None
        self._suspend_retry_at = 0.0
        self._arm_kind = None
        self._arm_at = 0.0
        self._last_suspend_error = ""
        self._report_inflight = False
        self._last_report_wall = 0.0
        self._last_mono = self._mono()
        decky.logger.info(
            "ScreenTime v3 loaded (enabled=%s, server=%s, played=%.0fs, limits=%s)",
            self.settings.get("enabled"), self.settings.get("server_url"),
            self.mirror.played_s, self.mirror.settings)
        self._task = asyncio.create_task(self._loop())

    async def _unload(self) -> None:
        for task in (self._task, self._report_task, self._suspend_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = None
        self._report_task = None
        self._suspend_task = None
        self._report_inflight = False
        self._suspend_in_flight = False
        self._persist_state()
        decky.logger.info("ScreenTime v3 unloaded.")

    async def _uninstall(self) -> None:
        decky.logger.info("ScreenTime v3 uninstalled.")

    # ---- self-update ----
    def _check_update_sync(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "current": self._plugin_version, "latest": "", "available": False,
            "notes": "", "published_at": "", "asset_url": "", "asset_size": 0,
            "error": "",
        }
        try:
            raw = http_get_bytes(UPDATE_CHECK_URL)
            release = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            result["error"] = "GitHub antwortet mit HTTP %s" % exc.code
            decky.logger.warning("ScreenTime: update check failed: HTTP %s", exc.code)
            return result
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", exc))[:120]
            result["error"] = "GitHub nicht erreichbar (%s)" % reason
            decky.logger.warning("ScreenTime: update check failed: %s", exc)
            return result
        except (OSError, ValueError) as exc:
            result["error"] = "GitHub nicht erreichbar (%s)" % str(exc)[:120]
            decky.logger.warning("ScreenTime: update check failed: %s", exc)
            return result
        if not isinstance(release, dict):
            result["error"] = "Ungültige GitHub-Antwort"
            return result
        latest = str(release.get("tag_name") or "").lstrip("vV")
        result["latest"] = latest
        result["notes"] = str(release.get("body") or "")[:4000]
        result["published_at"] = str(release.get("published_at") or "")
        if not latest or parse_version(latest) is None:
            result["error"] = "Release ohne gültigen Versions-Tag"
            return result
        assets = release.get("assets")
        asset = None
        if isinstance(assets, list):
            asset = next((a for a in assets if isinstance(a, dict)
                          and a.get("name") == UPDATE_ASSET_NAME), None)
        if asset is not None:
            result["asset_url"] = str(asset.get("browser_download_url") or "")
            try:
                result["asset_size"] = int(asset.get("size") or 0)
            except (TypeError, ValueError):
                result["asset_size"] = 0
        result["available"] = is_newer_version(latest, self._plugin_version)
        if result["available"] and not result["asset_url"]:
            result["available"] = False
            result["error"] = "Release enthält keine %s" % UPDATE_ASSET_NAME
        return result

    async def check_update(self, force: Any = False) -> Dict[str, Any]:
        now = self._now()
        if (not force and self._update_cache is not None
                and (now - self._update_cache_at) < UPDATE_CHECK_TTL_S):
            return dict(self._update_cache)
        result = await asyncio.to_thread(self._check_update_sync)
        self._update_cache = result
        self._update_cache_at = now
        return dict(result)

    async def download_update(self, version: Any = "") -> Dict[str, Any]:
        # Updates come only from the hardcoded GitHub release and do not
        # change limits, so they are allowed while the PIN lock is active.
        info = await self.check_update(False)
        wanted = str(version or "")
        if info.get("error") or not info.get("available") or (
                wanted and info.get("latest") != wanted):
            info = await self.check_update(True)
        if info.get("error"):
            return {"ok": False, "error": info["error"]}
        if not info.get("available"):
            return {"ok": False, "error": "Kein Update verfügbar"}
        latest = str(info.get("latest") or "")
        url = str(info.get("asset_url") or "")
        expected_prefix = "https://github.com/%s/releases/download/" % UPDATE_REPO
        if not url.startswith(expected_prefix):
            return {"ok": False, "error": "Unerwartete Download-URL"}
        safe_version = re.sub(r"[^0-9A-Za-z._-]", "_", latest)
        update_dir = self._ensure_dir(os.path.join(self._runtime_dir(), "update"))
        destination = os.path.join(update_dir, "ScreenTime-%s.zip" % safe_version)
        temp = destination + ".part"
        try:
            sha = await asyncio.to_thread(download_file, url, temp)
        except Exception as exc:  # noqa: BLE001
            try:
                os.remove(temp)
            except OSError:
                pass
            return {"ok": False, "error": "Download fehlgeschlagen (%s)" % str(exc)[:100]}
        check = inspect_update_zip(temp, expected_version=latest)
        if not check["ok"]:
            try:
                os.remove(temp)
            except OSError:
                pass
            return {"ok": False, "error": check["error"]}
        try:
            os.replace(temp, destination)
            for entry in os.listdir(update_dir):
                if entry.endswith(".zip") and entry != os.path.basename(destination):
                    try:
                        os.remove(os.path.join(update_dir, entry))
                    except OSError:
                        pass
        except OSError as exc:
            return {"ok": False, "error": "Update konnte nicht gespeichert werden (%s)" % str(exc)[:80]}
        return {
            "ok": True, "path": destination, "sha256": sha,
            "version": check["version"], "size": os.path.getsize(destination),
            "error": "",
        }

    # ---- IPC ----
    async def get_state(self) -> Dict[str, Any]:
        now = self._now()
        enabled = bool(self.settings.get("enabled", True))
        state = "idle"
        break_remaining = 0.0
        if enabled:
            st = self.mirror.state(now)
            if st == "locked":
                state = "locked"
            elif st == "break":
                state = "break"
                break_remaining = self.mirror.break_remaining(now)
            elif self._game_appid is not None:
                state = "playing"
        pin_status = self.pin.status() if self.pin is not None else {
            "pin_set": False, "unlocked": False, "lockout_remaining_s": 0.0}
        token_set = bool(self.settings.get("token"))
        connected = (token_set and self._last_contact_wall > 0
                     and (now - self._last_contact_wall) < 10.0
                     and not self._server_error)
        return {
            "enabled": enabled,
            "state": state,
            "game_running": self._game_appid is not None,
            "played_today_s": round(self.mirror.played_s, 1),
            "daily_limit_s": self.mirror.daily_limit_s(),
            "session_s": round(self.mirror.session_s, 1),
            "session_min": int(self.mirror.settings["session_min"]),
            "break_min": int(self.mirror.settings["break_min"]),
            "daily_limit_min": int(self.mirror.settings["daily_limit_min"]),
            "warn_sec": int(self.mirror.settings["warn_sec"]),
            "session_remaining_s": round(self.mirror.session_remaining(now), 1),
            "break_remaining_s": round(break_remaining, 1),
            "seconds_until_midnight": round(self.mirror.locked_remaining(now), 1),
            "pin_set": pin_status["pin_set"],
            "unlocked": pin_status["unlocked"],
            "lockout_remaining_s": pin_status["lockout_remaining_s"],
            "suspend_in_flight": self._suspend_in_flight,
            "suspend_error": self._last_suspend_error,
            "server_url": self.settings.get("server_url", DEFAULT_SERVER_URL),
            "token_set": token_set,
            "server_connected": connected,
            "server_error": self._server_error if token_set else "",
            "version": self._plugin_version,
        }

    async def set_settings(self, patch: Any) -> bool:
        if not isinstance(patch, dict) or self.pin is None:
            return False
        if not self.pin.can_change():
            return False
        allowed = {key: value for key, value in patch.items() if key in LIMIT_RANGES}
        if not allowed:
            return True
        if not self.settings.get("token"):
            self._server_error = "Token fehlt"
            return False
        clean = sanitize_limits(allowed, base=self.mirror.settings)
        try:
            snap = await self.client.set_settings(
                self.settings["server_url"], self.settings["token"], clean)
        except Exception as exc:  # noqa: BLE001
            self._server_error = str(exc)[:160]
            return False
        now = self._now()
        self.mirror.from_snapshot(snap, now)
        self._last_snapshot = snap
        self._last_snapshot_local_ms = int(now * 1000)
        self._server_error = ""
        self._last_contact_wall = now
        self._session_warned = False
        self._daily_warned = False
        self.pin.touch()
        self._maybe_persist(now, force=True)
        return True

    async def set_server_config(self, url: Any, token: Any = None) -> bool:
        if not isinstance(url, str) or self.pin is None:
            return False
        if not self.pin.can_change():
            return False
        url = url.strip().rstrip("/")
        if not (url.startswith("http://") or url.startswith("https://")):
            return False
        changed = False
        if url != self.settings.get("server_url"):
            self.settings["server_url"] = url
            changed = True
        if isinstance(token, str) and token.strip():
            new_token = token.strip()
            if new_token != self.settings.get("token"):
                self.settings["token"] = new_token
                changed = True
        if changed:
            self.pin.touch()
            self._save_settings()
            self._server_error = ""
            self._last_contact_wall = 0.0
            self._last_report_wall = 0.0
        return True

    async def set_enabled(self, enabled: Any) -> bool:
        if self.pin is None:
            return False
        if not self.pin.can_change():
            return False
        self.settings["enabled"] = bool(enabled)
        self.pin.touch()
        self._save_settings()
        if self.settings["enabled"]:
            self._last_report_wall = 0.0
            self._server_error = ""
            self._last_mono = self._mono()
        decky.logger.info("ScreenTime: enabled=%s", self.settings["enabled"])
        return True

    async def setup_pin(self, pin: Any) -> bool:
        if self.pin is None:
            return False
        ok = self.pin.setup(pin if isinstance(pin, str) else "")
        if ok:
            decky.logger.info("ScreenTime: PIN configured.")
        return ok

    async def unlock(self, pin: Any) -> bool:
        if self.pin is None:
            return False
        return self.pin.unlock(pin if isinstance(pin, str) else "")

    async def lock(self) -> None:
        if self.pin is not None:
            self.pin.lock()

    async def change_pin(self, new_pin: Any) -> bool:
        if self.pin is None:
            return False
        ok = self.pin.change(new_pin if isinstance(new_pin, str) else "")
        if ok:
            decky.logger.info("ScreenTime: PIN changed.")
        return ok

    async def remove_pin(self) -> bool:
        if self.pin is None:
            return False
        ok = self.pin.remove()
        if ok:
            decky.logger.info("ScreenTime: PIN removed.")
        return ok
