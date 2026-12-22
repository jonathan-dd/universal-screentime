"""Tests for the Universal ScreenTime Decky backend.

The plugin backend is a server-coordinated client; tests use a fake server
client backed by the real server Engine (server/app.py) so the wire protocol
stays compatible with the deployed server.
"""

import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import ssl
import sys
import tempfile
import types
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)


class FakeDecky(types.ModuleType):
    def __init__(self):
        super().__init__("decky")
        self.logger = logging.getLogger("screentime-test")
        self.events = []
        self.DECKY_PLUGIN_SETTINGS_DIR = tempfile.mkdtemp(prefix="st-settings-")
        self.DECKY_PLUGIN_RUNTIME_DIR = tempfile.mkdtemp(prefix="st-runtime-")
        self.DECKY_HOME = tempfile.mkdtemp(prefix="st-home-")
        self.DECKY_PLUGIN_DIR = ROOT

    async def emit(self, event, *args):
        self.events.append((event, args))


fake_decky = FakeDecky()
sys.modules.setdefault("decky", fake_decky)

spec = importlib.util.spec_from_file_location(
    "screentime_universal_main", os.path.join(ROOT, "main.py"))
main = importlib.util.module_from_spec(spec)
sys.modules["screentime_universal_main"] = main
spec.loader.exec_module(main)

# Load the real server Engine for protocol-level tests (optional when the
# decky-plugin folder is copied to another repo layout).
server_spec = importlib.util.spec_from_file_location(
    "universal_server_for_tests", os.path.join(REPO, "server", "app.py"))
server = None
if os.path.exists(os.path.join(REPO, "server", "app.py")):
    server = importlib.util.module_from_spec(server_spec)
    sys.modules["universal_server_for_tests"] = server
    server_spec.loader.exec_module(server)


class Clock:
    def __init__(self, wall=1_800_000_000.0, mono=1000.0):
        self.wall = wall
        self.mono = mono

    def now(self):
        return self.wall

    def advance(self, seconds, awake=True):
        self.wall += seconds
        if awake:
            self.mono += seconds


def new_plugin(clock=None):
    clock = clock or Clock()
    fake_decky.DECKY_PLUGIN_SETTINGS_DIR = tempfile.mkdtemp(prefix="st-settings-")
    fake_decky.DECKY_PLUGIN_RUNTIME_DIR = tempfile.mkdtemp(prefix="st-runtime-")
    plugin = main.Plugin()
    plugin._now = clock.now
    plugin._mono = lambda: clock.mono
    plugin._load_settings()
    plugin._load_state()
    plugin.pin = main.PinManager(plugin._pin_path(), now_fn=clock.now)
    plugin._last_mono = clock.mono
    return plugin, clock


class FakeServerClient:
    """In-process stand-in for HttpServerClient backed by server.Engine."""

    def __init__(self, engine, clock):
        self.engine = engine
        self.clock = clock
        self.ticks = []
        self.fail = False

    async def tick(self, base_url, token, device, session, seq, active_s):
        if self.fail:
            raise main.ServerError("nicht erreichbar (test)")
        self.ticks.append({"device": device, "session": session, "seq": seq,
                           "active_s": active_s})
        return self.engine.tick(device, session, seq, active_s, self.clock.now())

    async def set_settings(self, base_url, token, patch):
        if self.fail:
            raise main.ServerError("nicht erreichbar (test)")
        return self.engine.set_settings(patch, self.clock.now())

    async def get_state(self, base_url, token):
        if self.fail:
            raise main.ServerError("nicht erreichbar (test)")
        return self.engine.snapshot(self.clock.now())


class FakeDetector:
    def __init__(self, appid=None):
        self.appid = appid

    def detect(self):
        return self.appid


class MirrorTests(unittest.TestCase):
    def test_apply_active_and_break(self):
        m = main.Mirror()
        m.settings.update({"session_min": 1, "break_min": 1})
        now = 1_800_000_000.0
        m.roll(now)
        self.assertEqual(m.apply_active(30, now + 1), "normal")
        self.assertEqual(m.apply_active(30, now + 2), "break")
        self.assertEqual(m.session_s, 0.0)
        self.assertAlmostEqual(m.break_remaining(now + 2), 60.0, delta=0.1)

    def test_gap_resets_session_but_not_daily(self):
        m = main.Mirror()
        m.settings.update({"session_min": 10, "break_min": 1, "daily_limit_min": 30})
        now = 1_800_000_000.0
        m.roll(now)
        m.apply_active(300, now + 1)
        self.assertEqual(m.state(now + 50), "normal")
        self.assertAlmostEqual(m.session_s, 300.0)
        self.assertEqual(m.state(now + 62), "normal")
        self.assertEqual(m.session_s, 0.0)
        self.assertAlmostEqual(m.played_s, 300.0)

    def test_snapshot_conversion_with_server_offset(self):
        m = main.Mirror()
        local_now = 1_800_000_000.0
        snap = {
            "state": "break", "day": main.local_day(local_now),
            "server_now": local_now + 5, "played_today_s": 500.0,
            "session_s": 0.0, "last_active_wall": local_now + 5 - 100,
            "break_until": local_now + 5 + 600,
            "settings": {"daily_limit_min": 240, "session_min": 20,
                         "break_min": 20, "warn_sec": 60},
        }
        m.from_snapshot(snap, local_now)
        self.assertEqual(m.state(local_now + 1), "break")
        self.assertAlmostEqual(m.break_remaining(local_now + 1), 599.0, delta=0.1)
        self.assertEqual(m.state(local_now + 601), "normal")

    def test_invalid_snapshot_is_ignored_safely(self):
        m = main.Mirror()
        m.from_snapshot({"played_today_s": 10 ** 400, "settings": "x"}, 1000.0)
        self.assertGreaterEqual(m.played_s, 0.0)


class DetectorTests(unittest.TestCase):
    def _write(self, root, pid, name, data):
        path = os.path.join(root, str(pid))
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, name), "wb") as handle:
            handle.write(data)

    def test_scope_and_reaper_detection(self):
        root = tempfile.mkdtemp(prefix="st-proc-")
        self._write(root, 42, "cgroup", b"0::/app-steam-app570060-77.scope\n")
        self.assertEqual(main.GameDetector(proc_root=root).detect(), "570060")
        root2 = tempfile.mkdtemp(prefix="st-proc-")
        self._write(root2, 100, "cmdline",
                    b"/home/deck/Steam/ubuntu12_32/reaper\x00SteamLaunch\x00AppId=12345\x00")
        self.assertEqual(main.GameDetector(proc_root=root2).detect(), "12345")

    def test_idle_throttle(self):
        root = tempfile.mkdtemp(prefix="st-proc-")
        clock = {"m": 100.0}
        det = main.GameDetector(proc_root=root, idle_interval_s=2.0,
                                mono_fn=lambda: clock["m"])
        self.assertIsNone(det.detect())
        self._write(root, 42, "cgroup", b"0::/app-steam-app333-42.scope\n")
        self.assertIsNone(det.detect())
        clock["m"] += 2.0
        self.assertEqual(det.detect(), "333")


class PinTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="st-pin-")
        self.path = os.path.join(self.dir, "pin.json")
        self.now = 10_000.0
        self.pin = main.PinManager(self.path, now_fn=lambda: self.now)

    def test_setup_unlock_gating(self):
        self.assertFalse(self.pin.setup("12"))
        self.assertFalse(self.pin.setup("12ab"))
        self.assertFalse(self.pin.setup("１２３４"))
        self.assertTrue(self.pin.setup("1234"))
        self.pin.lock()
        self.assertFalse(self.pin.can_change())
        self.assertFalse(self.pin.unlock("0000"))
        self.assertTrue(self.pin.unlock("1234"))
        self.assertTrue(self.pin.can_change())

    def test_rate_limit_and_change(self):
        self.pin.setup("1234")
        self.pin.lock()
        for _ in range(main.MAX_FAILED_UNLOCK):
            self.pin.unlock("0000")
        self.assertFalse(self.pin.unlock("1234"))
        self.now += main.LOCKOUT_S + 1
        self.assertTrue(self.pin.unlock("1234"))
        self.assertTrue(self.pin.change("5678"))
        self.assertFalse(self.pin.verify("1234"))
        self.assertTrue(self.pin.remove())


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.old_settings_dir = fake_decky.DECKY_PLUGIN_SETTINGS_DIR
        self.old_runtime_dir = fake_decky.DECKY_PLUGIN_RUNTIME_DIR
        fake_decky.events = []

    def tearDown(self):
        fake_decky.DECKY_PLUGIN_SETTINGS_DIR = self.old_settings_dir
        fake_decky.DECKY_PLUGIN_RUNTIME_DIR = self.old_runtime_dir

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_decky_style_import_without_sys_modules(self):
        spec = importlib.util.spec_from_file_location(
            "_decky_import_test", os.path.join(ROOT, "main.py"))
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        instance = module.Plugin()
        self.assertTrue(hasattr(instance, "get_state"))

    def test_get_state_defaults(self):
        plugin, _ = new_plugin()
        state = self.run_async(plugin.get_state())
        self.assertEqual(state["state"], "idle")
        self.assertEqual(state["daily_limit_min"], 240)
        self.assertEqual(state["session_min"], 20)
        self.assertFalse(state["server_connected"])
        self.assertIn("server_url", state)
        self.assertFalse(state["token_set"])

    def test_pin_protects_settings_and_server_config(self):
        plugin, _ = new_plugin()
        self.assertTrue(self.run_async(plugin.setup_pin("2468")))
        self.run_async(plugin.lock())
        self.assertFalse(self.run_async(plugin.set_enabled(False)))
        self.assertFalse(self.run_async(plugin.set_settings({"session_min": 10})))
        self.assertFalse(self.run_async(plugin.set_server_config("http://x:1", "tok")))
        self.assertTrue(self.run_async(plugin.unlock("2468")))
        self.assertTrue(self.run_async(plugin.set_enabled(False)))
        self.assertTrue(self.run_async(plugin.set_server_config("http://192.0.2.1:8787/", "tok")))
        state = self.run_async(plugin.get_state())
        self.assertEqual(state["server_url"], "http://192.0.2.1:8787")
        self.assertTrue(state["token_set"])

    def test_invalid_server_url_rejected(self):
        plugin, _ = new_plugin()
        self.assertFalse(self.run_async(plugin.set_server_config("ftp://x", None)))
        self.assertFalse(self.run_async(plugin.set_server_config("not a url", None)))

    def test_enforce_arms_toast_then_suspends(self):
        plugin, clock = new_plugin()
        clock.mono = 500.0
        toasts = []
        calls = []

        async def scenario():
            async def fake_toast(title, body):
                toasts.append(body)

            plugin._emit_toast = fake_toast

            async def fake_suspend():
                calls.append(1)

            plugin._suspend_once = fake_suspend
            await plugin._enforce("break", 1200.0, 1000.0)
            self.assertEqual(len(toasts), 1)
            self.assertEqual(calls, [])
            await plugin._enforce("break", 1196.0, 1003.5)
            self.assertEqual(calls, [])
            await plugin._enforce("break", 1195.0, 1004.5)
            await asyncio.sleep(0)
            self.assertEqual(calls, [1])

        self.run_async(scenario())

    def test_quick_wake_is_success(self):
        plugin, clock = new_plugin()
        clock.wall = 30_000.0
        clock.mono = 700.0

        async def fake_systemctl(args):
            clock.wall += 2.0
            clock.mono += 0.2
            return 0, ""

        plugin._run_systemctl = fake_systemctl
        plugin._maybe_persist = lambda *a, **k: None
        self.run_async(plugin._suspend_once())
        self.assertEqual(plugin._suspend_retry_at, 0.0)
        self.assertEqual(plugin._last_suspend_error, "")

    def test_systemctl_failure_backoff_and_fallback(self):
        plugin, clock = new_plugin()
        clock.wall = 31_000.0
        calls = []

        async def fake_systemctl(args):
            calls.append(list(args))
            return 1, "inhibited"

        plugin._run_systemctl = fake_systemctl
        plugin._maybe_persist = lambda *a, **k: None
        self.run_async(plugin._suspend_once())
        self.assertEqual(calls, [["suspend"], ["suspend", "-i"]])
        self.assertGreater(plugin._suspend_retry_at, clock.wall)
        self.assertIn("inhibited", plugin._last_suspend_error)

    def test_systemctl_timeout_kills_process_group(self):
        plugin, _ = new_plugin()
        script_dir = tempfile.mkdtemp(prefix="st-bin-")
        script = os.path.join(script_dir, "fake-systemctl")
        pid_file = os.path.join(script_dir, "pid")
        with open(script, "w") as handle:
            handle.write("#!/bin/sh\necho $$ > " + pid_file + "\nsleep 30\n")
        os.chmod(script, 0o755)
        old_cmd = main.SYSTEMCTL
        old_timeout = main.SYSTEMCTL_TIMEOUT_S
        main.SYSTEMCTL = script
        main.SYSTEMCTL_TIMEOUT_S = 0.3
        try:
            rc, err = self.run_async(plugin._run_systemctl(["suspend"]))
        finally:
            main.SYSTEMCTL = old_cmd
            main.SYSTEMCTL_TIMEOUT_S = old_timeout
        self.assertIsNone(rc)
        self.assertIn("timed out", err)
        with open(pid_file) as handle:
            pid = int(handle.read().strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_settings_change_goes_to_server(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        plugin.client = FakeServerClient(engine, clock)
        plugin.settings["token"] = "tok"
        self.assertTrue(self.run_async(plugin.set_settings({"daily_limit_min": 300})))
        self.assertEqual(plugin.mirror.settings["daily_limit_min"], 300)
        self.assertEqual(engine.settings["daily_limit_min"], 300)
        self.assertEqual(self.run_async(plugin.get_state())["server_error"], "")

    def test_settings_fail_when_server_unreachable(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        client = FakeServerClient(engine, clock)
        client.fail = True
        plugin.client = client
        plugin.settings["token"] = "tok"
        self.assertFalse(self.run_async(plugin.set_settings({"session_min": 30})))
        self.assertIn("nicht erreichbar", plugin._server_error)

    def test_reports_active_time_and_applies_snapshot(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        client = FakeServerClient(engine, clock)
        plugin.client = client
        plugin.settings["token"] = "tok"
        plugin.detector = FakeDetector("570060")

        async def scenario():
            for _ in range(5):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            # Reports were sent; the total reported active time is 5 s.
            self.assertGreaterEqual(len(client.ticks), 1)
            self.assertEqual(client.ticks[0]["device"], "deck")
            total_active = sum(t["active_s"] for t in client.ticks)
            self.assertAlmostEqual(total_active, 5.0, delta=0.01)
            self.assertAlmostEqual(plugin.mirror.played_s, 5.0, delta=0.01)
            self.assertEqual(plugin._pending_active_s, 0.0)
            self.assertGreater(plugin._last_contact_wall, 0.0)

        self.run_async(scenario())

    def test_shared_break_triggered_by_phone_suspends_deck(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        engine.settings.update({"session_min": 5, "break_min": 5})
        client = FakeServerClient(engine, clock)
        plugin.client = client
        plugin.settings["token"] = "tok"
        plugin.detector = FakeDetector("570060")
        suspends = []

        async def fake_toast(title, body):
            pass

        async def fake_suspend():
            suspends.append(clock.wall)

        plugin._emit_toast = fake_toast
        plugin._suspend_once = fake_suspend

        async def scenario():
            # Phone used the whole session budget; server starts a break.
            engine.tick("pixel", "p1", 1, 300.0, clock.now())
            for _ in range(12):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(engine.snapshot(clock.now())["state"], "break")
            self.assertEqual(plugin.mirror.state(clock.now()), "break")
            self.assertEqual(len(suspends), 1)

        self.run_async(scenario())

    def test_offline_mirror_keeps_enforcing_and_pending_flushed_later(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        engine.settings.update({"session_min": 5, "break_min": 5})
        client = FakeServerClient(engine, clock)
        plugin.client = client
        plugin.settings["token"] = "tok"
        plugin.detector = FakeDetector("570060")
        plugin._emit_toast = lambda title, body: asyncio.sleep(0)
        plugin._suspend_once = lambda: asyncio.sleep(0)

        async def scenario():
            # Sync once while online.
            clock.advance(1.0)
            await plugin._tick_once()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(plugin._server_error, "")
            # Go offline for a full session.
            client.fail = True
            for _ in range(305):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertGreater(plugin.mirror.played_s, 295.0)
            self.assertEqual(plugin.mirror.state(clock.now()), "break")
            self.assertGreater(plugin._pending_active_s, 290.0)
            # Server back: the buffered active time is delivered.
            client.fail = False
            clock.advance(1.0)
            await plugin._tick_once()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(plugin._server_error, "")
            self.assertGreater(engine.snapshot(clock.now())["played_today_s"], 290.0)

        self.run_async(scenario())

    def test_break_only_suspends_while_game_runs(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        engine.settings.update({"session_min": 5, "break_min": 5})
        plugin.client = FakeServerClient(engine, clock)
        plugin.settings["token"] = "tok"
        plugin.detector = FakeDetector(None)
        plugin._emit_toast = lambda title, body: asyncio.sleep(0)
        suspends = []

        async def fake_suspend():
            suspends.append(clock.wall)

        plugin._suspend_once = fake_suspend

        async def scenario():
            engine.tick("pixel", "p1", 1, 300.0, clock.now())
            for _ in range(8):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(plugin.mirror.state(clock.now()), "break")
            self.assertEqual(suspends, [])
            # Starting a game during the break arms and enforces the suspend.
            plugin.detector.appid = "570060"
            for _ in range(8):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(len(suspends), 1)

        self.run_async(scenario())

    def test_closing_game_during_grace_cancels_suspend(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        engine.settings.update({"session_min": 5, "break_min": 5})
        plugin.client = FakeServerClient(engine, clock)
        plugin.settings["token"] = "tok"
        plugin.detector = FakeDetector("570060")
        plugin._emit_toast = lambda title, body: asyncio.sleep(0)
        suspends = []

        async def fake_suspend():
            suspends.append(clock.wall)

        plugin._suspend_once = fake_suspend

        async def scenario():
            engine.tick("pixel", "p1", 1, 300.0, clock.now())
            for _ in range(3):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            self.assertIsNotNone(plugin._arm_kind)
            # Game is closed before the grace period ends.
            plugin.detector.appid = None
            for _ in range(6):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(suspends, [])
            self.assertIsNone(plugin._arm_kind)

        self.run_async(scenario())

    def test_without_token_no_server_calls_and_clean_state(self):
        if server is None:
            self.skipTest("server module not available")
        plugin, clock = new_plugin()
        engine = server.Engine(now_fn=clock.now)
        client = FakeServerClient(engine, clock)
        plugin.client = client
        plugin.detector = FakeDetector("570060")

        async def scenario():
            for _ in range(3):
                clock.advance(1.0)
                await plugin._tick_once()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(client.ticks, [])
            state = await plugin.get_state()
            self.assertFalse(state["token_set"])
            self.assertEqual(state["server_error"], "")
            self.assertFalse(state["server_connected"])
            self.assertFalse(await plugin.set_settings({"session_min": 30}))
            self.assertEqual(plugin.mirror.settings["session_min"], 20)

        self.run_async(scenario())


def make_plugin_zip(path, version, name="ScreenTime"):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("%s/plugin.json" % name, json.dumps({
            "name": "ScreenTime", "version": version, "main": "main.py"}))
        archive.writestr("%s/main.py" % name, "# test\n")
        archive.writestr("%s/dist/index.js" % name, "export default 1;\n")
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self._orig_http = main.http_get_bytes
        self._orig_download = main.download_file
        self.old_settings_dir = fake_decky.DECKY_PLUGIN_SETTINGS_DIR
        self.old_runtime_dir = fake_decky.DECKY_PLUGIN_RUNTIME_DIR

    def tearDown(self):
        main.http_get_bytes = self._orig_http
        main.download_file = self._orig_download
        fake_decky.DECKY_PLUGIN_SETTINGS_DIR = self.old_settings_dir
        fake_decky.DECKY_PLUGIN_RUNTIME_DIR = self.old_runtime_dir

    def release_json(self, tag, asset_name="ScreenTime-decky.zip"):
        asset_url = ("https://github.com/jonathan-dd/universal-screentime/"
                     "releases/download/%s/%s" % (tag, asset_name))
        return json.dumps({
            "tag_name": tag, "body": "notes", "published_at": "2026-12-21T00:00:00Z",
            "assets": [{"name": asset_name, "browser_download_url": asset_url,
                        "size": 1234}],
        }).encode("utf-8")

    def test_version_compare(self):
        self.assertEqual(main.parse_version("v3.1.0"), (3, 1, 0))
        self.assertTrue(main.is_newer_version("v3.1.0", "3.0.2"))
        self.assertFalse(main.is_newer_version("v3.0.2", "3.0.2"))
        self.assertFalse(main.is_newer_version("v3.0.1", "3.0.2"))
        self.assertFalse(main.is_newer_version("kaputt", "3.0.2"))

    def test_ssl_context_uses_bundled_ca_bundle(self):
        main._SSL_CONTEXT = None
        ctx = main._ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "cacert.pem")))

    def test_check_update_reports_newer_release(self):
        plugin, _ = new_plugin()
        main.http_get_bytes = lambda url, timeout=8.0: self.release_json("v9.9.9")
        info = asyncio.run(plugin.check_update(True))
        self.assertTrue(info["available"])
        self.assertEqual(info["latest"], "9.9.9")
        self.assertEqual(info["current"], plugin._plugin_version)
        self.assertTrue(info["asset_url"].endswith("/ScreenTime-decky.zip"))
        self.assertEqual(info["error"], "")

    def test_check_update_ignores_current_and_handles_errors(self):
        plugin, _ = new_plugin()
        main.http_get_bytes = lambda url, timeout=8.0: self.release_json(
            "v" + plugin._plugin_version)
        info = asyncio.run(plugin.check_update(True))
        self.assertFalse(info["available"])
        self.assertEqual(info["error"], "")

        def fail(url, timeout=8.0):
            raise OSError("offline")

        main.http_get_bytes = fail
        info = asyncio.run(plugin.check_update(True))
        self.assertFalse(info["available"])
        self.assertIn("nicht erreichbar", info["error"])

    def test_download_update_saves_verified_zip(self):
        plugin, _ = new_plugin()
        target_version = "9.9.9"
        main.http_get_bytes = lambda url, timeout=8.0: self.release_json(
            "v" + target_version)

        def fake_download(url, destination, timeout=60.0):
            return make_plugin_zip(destination, target_version)

        main.download_file = fake_download
        result = asyncio.run(plugin.download_update(target_version))
        self.assertTrue(result["ok"])
        self.assertEqual(result["version"], target_version)
        self.assertEqual(len(result["sha256"]), 64)
        self.assertTrue(os.path.exists(result["path"]))
        self.assertTrue(result["path"].endswith("ScreenTime-9.9.9.zip"))
        self.assertEqual(result["error"], "")

    def test_download_update_rejects_wrong_zip_version(self):
        plugin, _ = new_plugin()
        main.http_get_bytes = lambda url, timeout=8.0: self.release_json("v9.9.9")
        main.download_file = lambda url, destination, timeout=60.0: make_plugin_zip(
            destination, "9.9.8")
        result = asyncio.run(plugin.download_update("9.9.9"))
        self.assertFalse(result["ok"])
        self.assertIn("passt nicht", result["error"])
        self.assertFalse(os.path.exists(result["path"] if "path" in result else ""))

    def test_download_update_works_while_pin_locked(self):
        plugin, _ = new_plugin()
        main.http_get_bytes = lambda url, timeout=8.0: self.release_json("v9.9.9")
        main.download_file = lambda url, destination, timeout=60.0: make_plugin_zip(
            destination, "9.9.9")
        asyncio.run(plugin.setup_pin("1234"))
        asyncio.run(plugin.lock())
        result = asyncio.run(plugin.download_update("9.9.9"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["version"], "9.9.9")

    def test_download_update_rejects_foreign_url(self):
        plugin, _ = new_plugin()
        payload = json.dumps({
            "tag_name": "v9.9.9", "assets": [{
                "name": "ScreenTime-decky.zip",
                "browser_download_url": "https://evil.example/ScreenTime-decky.zip"}],
        }).encode("utf-8")
        main.http_get_bytes = lambda url, timeout=8.0: payload
        result = asyncio.run(plugin.download_update("9.9.9"))
        self.assertFalse(result["ok"])
        self.assertIn("Download-URL", result["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
