"""Tests for the Universal ScreenTime coordination server."""

import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("screentime_server", os.path.join(ROOT, "app.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

BASE = time.mktime((2027, 1, 15, 8, 0, 0, 0, 0, -1))


class Clock:
    def __init__(self, t=BASE):
        self.t = t

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def new_engine(settings=None, clock=None):
    clock = clock or Clock()
    eng = srv.Engine(now_fn=clock.now)
    if settings:
        # Tests may use shorter-than-production values (e.g. 1 min sessions).
        eng.settings = dict(srv.DEFAULT_SETTINGS)
        eng.settings.update(settings)
    return eng, clock


class EngineTests(unittest.TestCase):
    def test_defaults_and_initial_snapshot(self):
        eng, _ = new_engine()
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "normal")
        self.assertEqual(snap["settings"]["daily_limit_min"], 240)
        self.assertEqual(snap["session_remaining_s"], 1200.0)
        self.assertEqual(snap["daily_remaining_s"], 240 * 60.0)
        self.assertEqual(snap["break_until"], 0.0)

    def test_ticks_from_multiple_devices_add_up(self):
        eng, clock = new_engine()
        eng.tick("deck", "s1", 1, 10.0)
        clock.advance(2)
        snap = eng.tick("pixel", "p1", 1, 5.5)
        self.assertAlmostEqual(snap["played_today_s"], 15.5)
        self.assertAlmostEqual(snap["session_s"], 15.5)
        self.assertAlmostEqual(snap["session_remaining_s"], 1200 - 15.5)

    def test_session_limit_starts_global_break(self):
        eng, clock = new_engine({"session_min": 1, "break_min": 1,
                                 "daily_limit_min": 30})
        eng.tick("deck", "s1", 1, 30.0)
        clock.advance(1)
        snap = eng.tick("pixel", "p1", 1, 30.0)
        self.assertEqual(snap["state"], "break")
        self.assertAlmostEqual(snap["break_until"], clock.t + 60.0)
        self.assertAlmostEqual(snap["session_s"], 0.0)
        # Active reports during the break are ignored.
        clock.advance(10)
        snap = eng.tick("pixel", "p1", 2, 20.0)
        self.assertEqual(snap["state"], "break")
        self.assertAlmostEqual(snap["played_today_s"], 60.0)
        # After the break the state is normal and a fresh session starts.
        clock.advance(51)
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "normal")
        self.assertAlmostEqual(snap["session_s"], 0.0)
        snap = eng.tick("pixel", "p1", 3, 5.0)
        self.assertAlmostEqual(snap["session_s"], 5.0)
        self.assertAlmostEqual(snap["played_today_s"], 65.0)

    def test_long_gap_resets_session_only(self):
        eng, clock = new_engine({"session_min": 10, "break_min": 5,
                                 "daily_limit_min": 120})
        eng.tick("deck", "s1", 1, 300.0)          # 5 min
        clock.advance(299)
        snap = eng.snapshot()
        self.assertAlmostEqual(snap["session_s"], 300.0)
        clock.advance(2)                           # gap >= 5 min
        snap = eng.snapshot()
        self.assertAlmostEqual(snap["session_s"], 0.0)
        self.assertAlmostEqual(snap["played_today_s"], 300.0)
        snap = eng.tick("deck", "s1", 2, 60.0)
        self.assertAlmostEqual(snap["session_s"], 60.0)

    def test_daily_limit_locks_until_midnight(self):
        eng, clock = new_engine({"session_min": 120, "break_min": 5,
                                 "daily_limit_min": 30})
        for seq in range(1, 31):
            clock.advance(60)
            eng.tick("deck", "s1", seq, 60.0)
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "locked")
        self.assertAlmostEqual(snap["played_today_s"], 1800.0)
        self.assertAlmostEqual(snap["daily_remaining_s"], 0.0)
        self.assertEqual(snap["locked_until"], srv.next_midnight(clock.t))
        # Locked ignores active time.
        clock.advance(60)
        snap = eng.tick("pixel", "p1", 1, 60.0)
        self.assertEqual(snap["state"], "locked")
        self.assertAlmostEqual(snap["played_today_s"], 1800.0)
        # Midnight resets the day and lifts the lock.
        clock.t = srv.next_midnight(clock.t) + 1
        snap = eng.snapshot()
        self.assertEqual(snap["state"], "normal")
        self.assertEqual(snap["played_today_s"], 0.0)
        self.assertAlmostEqual(snap["session_s"], 0.0)

    def test_raising_daily_limit_unlocks(self):
        eng, clock = new_engine({"session_min": 120, "break_min": 5,
                                 "daily_limit_min": 30})
        eng.tick("deck", "s1", 1, 1800.0)
        self.assertEqual(eng.snapshot()["state"], "locked")
        clock.advance(5)
        snap = eng.set_settings({"daily_limit_min": 60})
        self.assertEqual(snap["state"], "normal")
        self.assertAlmostEqual(snap["daily_remaining_s"], 1800.0)

    def test_lowering_session_limit_starts_break_immediately(self):
        eng, clock = new_engine({"session_min": 20, "break_min": 10,
                                 "daily_limit_min": 120})
        eng.tick("deck", "s1", 1, 600.0)  # 10 min of 20
        clock.advance(2)
        snap = eng.set_settings({"session_min": 10})
        self.assertEqual(snap["state"], "break")
        self.assertAlmostEqual(snap["break_until"], clock.t + 600.0)

    def test_tick_deduplication(self):
        eng, clock = new_engine()
        snap1 = eng.tick("deck", "sessA", 5, 10.0)
        self.assertAlmostEqual(snap1["played_today_s"], 10.0)
        # Retry of the same request must not count twice.
        snap2 = eng.tick("deck", "sessA", 5, 10.0)
        self.assertAlmostEqual(snap2["played_today_s"], 10.0)
        clock.advance(2)
        snap3 = eng.tick("deck", "sessA", 6, 2.0)
        self.assertAlmostEqual(snap3["played_today_s"], 12.0)
        # A restarted client uses a new session id, even with seq starting low.
        snap4 = eng.tick("deck", "sessB", 1, 3.0)
        self.assertAlmostEqual(snap4["played_today_s"], 15.0)

    def test_invalid_tick_arguments(self):
        eng, _ = new_engine()
        with self.assertRaises(ValueError):
            eng.tick("bad device!", "s1", 1, 1.0)
        with self.assertRaises(ValueError):
            eng.tick("deck", "bad session!", 1, 1.0)
        with self.assertRaises(ValueError):
            eng.tick("deck", "s1", -1, 1.0)
        with self.assertRaises(ValueError):
            eng.tick("deck", "s1", True, 1.0)
        # Negative / absurd active values are clamped, not errors.
        snap = eng.tick("deck", "s1", 1, -5.0)
        self.assertAlmostEqual(snap["played_today_s"], 0.0)
        snap = eng.tick("deck", "s1", 2, 1e9)
        self.assertLessEqual(snap["played_today_s"], srv.MAX_ACTIVE_TICK_S)

    def test_settings_are_clamped(self):
        eng, _ = new_engine()
        snap = eng.set_settings({"daily_limit_min": 99999, "session_min": 1,
                                 "break_min": "junk", "warn_sec": 300,
                                 "unknown": 7})
        s = snap["settings"]
        self.assertEqual(s["daily_limit_min"], 960)
        self.assertEqual(s["session_min"], 5)
        self.assertEqual(s["break_min"], 20)
        self.assertEqual(s["warn_sec"], 300)
        self.assertNotIn("unknown", s)
        with self.assertRaises(ValueError):
            eng.set_settings("nope")

    def test_state_persistence_roundtrip(self):
        eng, clock = new_engine({"session_min": 1, "break_min": 2,
                                 "daily_limit_min": 30})
        eng.tick("deck", "s1", 7, 40.0)
        clock.advance(1)
        data = eng.to_state()
        restored = srv.Engine(data, now_fn=clock.now)
        self.assertAlmostEqual(restored.played_s, 40.0)
        self.assertAlmostEqual(restored.session_s, 40.0)
        self.assertEqual(restored.devices["deck"]["last_seq"], 7)
        # Duplicate after restart is still ignored.
        snap = restored.tick("deck", "s1", 7, 40.0)
        self.assertAlmostEqual(snap["played_today_s"], 40.0)

    def test_persistence_next_day_resets(self):
        eng, clock = new_engine()
        eng.tick("deck", "s1", 1, 300.0)
        data = eng.to_state()
        clock.t = srv.next_midnight(clock.t) + 10
        restored = srv.Engine(data, now_fn=clock.now)
        self.assertEqual(restored.played_s, 0.0)
        self.assertEqual(restored.session_s, 0.0)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="st-http-")
        self.state_path = os.path.join(self.tmp, "state.json")
        self.clock = Clock()
        self.store = srv.Store(self.state_path, "secret", now_fn=self.clock.now)
        self.server = srv.make_server("127.0.0.1", 0, self.store)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, token="secret"):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("X-ScreenTime-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_healthz_has_no_auth(self):
        status, body = self.request("GET", "/healthz", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def test_auth_required(self):
        for method, path in (("GET", "/api/state"),
                             ("POST", "/api/tick"),
                             ("POST", "/api/settings")):
            status, body = self.request(method, path, body={} if method == "POST" else None,
                                        token=None)
            self.assertEqual(status, 401)
            status, body = self.request(method, path, body={} if method == "POST" else None,
                                        token="wrong")
            self.assertEqual(status, 401)

    def test_tick_settings_and_state(self):
        status, body = self.request("POST", "/api/tick",
                                    {"device": "deck", "session": "s1",
                                     "seq": 1, "active_s": 12.5})
        self.assertEqual(status, 200)
        self.assertAlmostEqual(body["played_today_s"], 12.5)
        status, body = self.request("POST", "/api/settings",
                                    {"daily_limit_min": 180})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["daily_limit_min"], 180)
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["daily_limit_min"], 180)
        # State file was written.
        with open(self.state_path) as handle:
            saved = json.load(handle)
        self.assertAlmostEqual(saved["played_s"], 12.5)
        # A restarted server resumes from the state file.
        store2 = srv.Store(self.state_path, "secret", now_fn=self.clock.now)
        self.assertAlmostEqual(store2.snapshot()["played_today_s"], 12.5)
        self.assertEqual(store2.snapshot()["settings"]["daily_limit_min"], 180)

    def test_bad_requests(self):
        status, _ = self.request("POST", "/api/tick", ["nope"])
        self.assertEqual(status, 400)
        status, _ = self.request("POST", "/api/tick",
                                 {"device": "BAD DEVICE", "session": "s",
                                  "seq": 1, "active_s": 1})
        self.assertEqual(status, 400)
        status, _ = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        status, _ = self.request("POST", "/api/nope", {})
        self.assertEqual(status, 404)

    def test_empty_token_disables_auth(self):
        store = srv.Store(None, "", now_fn=self.clock.now)
        self.assertTrue(store.check_token(None))
        self.assertTrue(store.check_token("anything"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
