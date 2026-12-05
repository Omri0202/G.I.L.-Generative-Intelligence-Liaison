"""
The Mac backend plugged into the shared gesture code: the watcher (pointer + actions), the service (camera
process), the local hub (setup & self-check page), and the menu-bar app's own logic. macOS is faked.
"""
import sys, os, json, shutil, tempfile, threading, time, unittest, http.client
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gesture_catalog as cat
import gesture_platform
import gesture_service as svc_mod
import gestures
from mac import (app as mac_app, backend as mac_backend, camera_worker as cw, cli, links, paths, pointer, proc, system,
                 window, session as session_mod, setup_flow)
from tests.macfakes import FakeAV, FakeAppKit, FakeAppServices, FakeQuartz, Sys
from tests.test_gestures import FPS, _FakePy, _RunNow, _TempPrefs

ROOT = Path(__file__).resolve().parent.parent
VOLUME = (0, "output volume:40, input volume:1, alert volume:1, output muted:false", "")


def wait_for(cond, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# ── the backend itself ────────────────────────────────────────────────────────

class TestBackend(unittest.TestCase):

    def test_the_camera_process_is_the_app_itself_when_packaged(self):
        b = mac_backend.MacBackend()
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", "/x/GIL.app/Contents/MacOS/GIL"), \
             patch.dict(os.environ):
            os.environ.pop("GIL_FAKE_CAMERA", None)
            self.assertEqual(b.viewer_command(42), ["/x/GIL.app/Contents/MacOS/GIL", "--camera-worker", "--parent", "42"])
            self.assertIsNone(b.viewer_cwd())
            self.assertEqual(b.cannot_run(), "")

    def test_from_source_it_is_python_dash_m_mac_in_the_project_folder(self):
        b = mac_backend.MacBackend()
        with patch.object(sys, "frozen", False, create=True), patch.dict(os.environ):
            os.environ.pop("GIL_FAKE_CAMERA", None)
            cmd = b.viewer_command(42)
        self.assertEqual(cmd[1:], ["-m", "mac", "--camera-worker", "--parent", "42"])
        self.assertTrue((Path(b.viewer_cwd()) / "mac" / "__main__.py").is_file())

    def test_a_test_picture_can_stand_in_for_the_camera(self):
        with patch.dict(os.environ, {"GIL_FAKE_CAMERA": "/tmp/a.png"}), patch.object(sys, "frozen", True, create=True):
            self.assertEqual(mac_backend.MacBackend().viewer_command(1)[-2:], ["--source", "/tmp/a.png"])

    def test_missing_libraries_are_explained(self):
        with patch.object(sys, "frozen", False, create=True), patch("importlib.util.find_spec", lambda n: None):
            msg = mac_backend.MacBackend().cannot_run()
        self.assertIn("cv2 and mediapipe", msg)
        self.assertIn("pip", msg)

    def test_has_camera(self):
        b = mac_backend.MacBackend()
        with Sys(av=FakeAV(devices=0)):
            self.assertFalse(b.has_camera())
        with Sys(av=FakeAV(devices=2)):
            self.assertTrue(b.has_camera())
        with Sys():
            self.assertTrue(b.has_camera())                  # can't tell → assume there is one

    def test_it_is_a_pointer_and_a_screen_size_and_the_quick_actions(self):
        b = mac_backend.MacBackend()
        with Sys(quartz=FakeQuartz(screen=(1512, 982)), run={"osascript": VOLUME}):
            self.assertEqual(b.screen_size(), (1512, 982))
            self.assertIsInstance(b.pointer(), pointer.MacPointer)
            self.assertEqual(b.run_quick("volume_up"), (True, "Volume 50%"))
            self.assertIsNone(b.run_quick("dnd_toggle"))

    def test_gesture_platform_is_none_on_windows_and_swappable(self):
        gesture_platform.reset()
        if sys.platform != "darwin":
            self.assertIsNone(gesture_platform.backend())
        sentinel = object()
        gesture_platform.set_backend(sentinel)
        try:
            self.assertIs(gesture_platform.backend(), sentinel)
        finally:
            gesture_platform.reset()
        if sys.platform != "darwin":
            self.assertIsNone(gesture_platform.backend())


class _OnAMac(_TempPrefs):
    """Run the shared gesture code as if on a Mac: the Mac backend in place, macOS faked."""

    def setUp(self):
        super().setUp()
        self.sys = Sys(quartz=FakeQuartz(screen=(1440, 900)), appkit=FakeAppKit(), av=FakeAV(),
                       appsvc=FakeAppServices(True), run={"osascript": VOLUME})
        self.sys.__enter__()
        quick = cat.quick_for(True)
        self._mp = [patch.object(cat, "QUICK", quick), patch.object(cat, "QUICK_BY_ID", {q["id"]: q for q in quick}),
                    patch.object(cat, "APPS", cat._APPS_MAC)]
        for p in self._mp:
            p.start()
        gesture_platform.set_backend(mac_backend.MacBackend())
        self.q = self.sys.mods["Quartz"]

    def tearDown(self):
        gesture_platform.reset()
        for p in self._mp:
            p.stop()
        self.sys.__exit__(None, None, None)
        super().tearDown()


# ── the watcher on a Mac ──────────────────────────────────────────────────────

class TestWatcherOnAMac(_OnAMac):

    def setUp(self):
        super().setUp()
        self._wp = [patch.object(gestures, "_config", {k: dict(v) for k, v in cat.default_bindings_for(True).items()}),
                    patch.object(gestures.threading, "Thread", _RunNow)]
        for p in self._wp:
            p.start()
        self.w = gestures.GestureWatcher()
        self.said, self.written = [], []
        self.w._say = self.said.append
        self.w._write_result = self.written.append
        self.py = pointer.MacPointer()
        self.t, self.n = 1000.0, 0

    def tearDown(self):
        for p in self._wp:
            p.stop()
        super().tearDown()

    def show(self, secs, gesture, x=0.5, y=0.5, hand=True, sweep=0.0):
        for i in range(max(1, round(secs * FPS))):
            self.t += 1 / FPS
            self.n += 1
            self.w._frame({"ts": float(self.n), "gesture": gesture, "gesture2": None, "x": x + sweep * i, "y": y,
                           "hand": hand}, self.t, self.py)

    def enter_cursor(self, y=0.4):
        self.show(1.5, "index_point", x=0.5, y=y)
        self.assertEqual(self.w._mode, "cursor")

    def moves(self):
        return [e["pos"] for e in self.q.events if e["kind"] == self.q.kCGEventMouseMoved]

    def test_the_screen_is_measured_in_points(self):
        self.assertEqual((self.w._screen_w, self.w._screen_h), (1440, 900))

    # -- actions --
    def test_quick_actions_run_through_the_mac_and_report_back(self):
        self.w._execute_builtin("volume_up")
        self.assertEqual(self.written, ["Volume 50%"])
        self.assertEqual(self.said, ["Volume 50%"])
        self.assertIn("set volume output volume 50", self.sys.ran("osascript")[-1][2])

    def test_an_action_the_mac_does_not_have_does_nothing_quietly(self):
        self.w._execute_builtin("dnd_toggle")
        self.w._execute_builtin("open_chat")
        self.w._execute_builtin("no_such_thing")
        self.assertEqual(self.written, [])

    def test_a_failed_action_says_why_instead_of_staying_silent(self):
        self.sys.script["osascript"] = (1, "", "execution error")
        self.w._execute_builtin("mute_toggle")
        self.assertIn("couldn't", self.written[-1])

    def test_media_keys_need_accessibility_and_say_so_when_it_is_off(self):
        self.sys.mods["ApplicationServices"].trusted = False
        self.w._execute_builtin("play_pause")
        self.assertIn("Accessibility", self.written[-1])
        self.assertEqual(self.sys.mods["AppKit"].media_events, [])

    def test_the_combos_use_the_mac_versions(self):
        self.w._max_volume()
        self.assertIn("set volume output volume 100", self.sys.ran("osascript")[-1][2])
        self.w._lock_screen()
        self.assertEqual(self.written[-1], "Screen locked")
        system._hidden_pids.clear()
        self.w._show_desktop()
        self.assertIn("Desktop shown", self.written[-1])
        system._hidden_pids.clear()

    def test_turn_gestures_off_still_goes_through_the_shared_path(self):
        called = []
        self.w._extra = {"gestures_off": lambda: called.append(1)}
        with patch.object(gestures, "GOODBYE_SECONDS", 0):
            self.w._execute_builtin("gestures_off")
        self.assertEqual(called, [1])
        self.assertEqual(self.written, ["Gestures off"])

    def test_the_hold_to_run_path_reaches_the_mac_action_for_a_real_gesture(self):
        self.show(2.0, "thumbs_up")                         # the default Mac binding for thumbs up is volume up
        self.assertTrue(self.written)
        self.assertTrue(all(m.startswith("Volume") for m in self.written), self.written)

    def test_the_test_button_opens_links_through_the_mac(self):
        cat.set_binding("call_me", {"type": "open_url", "target": "https://mail.google.com/"})
        ok, _msg = self.w.run_binding("call_me")
        self.assertTrue(ok)
        self.assertEqual(self.sys.ran("open")[-1], [proc.OPEN, "https://mail.google.com/"])

    def test_the_test_button_opens_apps_through_the_mac(self):
        cat.set_binding("peace", {"type": "open_app", "target": "Calculator"})
        with patch.object(links, "app_path", lambda b: None):
            ok, _msg = self.w.run_binding("peace")
        self.assertTrue(ok)
        self.assertTrue(any(c[1:] == ["-a", "Calculator"] for c in self.sys.ran("open")))

    # -- the pointer --
    def test_pointing_moves_the_pointer_in_points_never_past_the_screen(self):
        self.enter_cursor()
        self.q.events.clear()
        self.show(2.5, "index_point", x=0.2, y=0.4, sweep=0.012)      # the hand travels right across the picture
        pos = self.moves()
        self.assertGreater(len(pos), 10)
        xs = [p[0] for p in pos]
        self.assertEqual(xs[8:], sorted(xs[8:]))                      # after catching up with the hand, it followed it to the right
        self.assertGreater(xs[-1], 700)
        self.assertLessEqual(max(xs), 1439)                           # points: 1440 wide, not the 2880 pixels
        self.assertGreaterEqual(min(xs), 0)
        self.assertTrue(all(0 <= p[1] <= 899 for p in pos))
        self.assertAlmostEqual(xs[-1], int(self.w._cur_x * 1440), delta=1)

    def test_it_starts_from_where_the_pointer_already_is(self):
        self.q.loc = (720.0, 450.0)
        self.enter_cursor(y=0.43)
        self.assertAlmostEqual(self.w._cur_x, 0.5, delta=0.1)         # no jump to a corner when the cursor starts

    def test_a_pinch_after_pointing_clicks_once(self):
        self.enter_cursor()
        self.q.events.clear()
        self.show(0.4, "pinch", y=0.4)
        self.show(0.3, "index_point", y=0.4)
        kinds = self.q.kinds()
        self.assertEqual(kinds.count(self.q.kCGEventLeftMouseDown), 1)
        self.assertEqual(kinds.count(self.q.kCGEventLeftMouseUp), 1)
        down = [e for e in self.q.events if e["kind"] == self.q.kCGEventLeftMouseDown][0]
        self.assertEqual(down["fields"][self.q.kCGMouseEventClickState], 1)

    def test_a_held_pinch_drags_with_dragged_events_and_lets_go(self):
        self.enter_cursor()
        self.q.events.clear()
        self.show(1.2, "pinch", y=0.4)                                 # held: the button goes down…
        self.show(0.5, "pinch", x=0.6, y=0.4, sweep=0.01)              # …and the hand moves: the Mac needs "dragged" events
        self.show(0.5, "index_point", x=0.6, y=0.4)                    # …then lets go
        kinds = self.q.kinds()
        self.assertEqual(kinds.count(self.q.kCGEventLeftMouseDown), 1)
        self.assertIn(self.q.kCGEventLeftMouseDragged, kinds)
        buttons = [k for k in kinds if k in (self.q.kCGEventLeftMouseDown, self.q.kCGEventLeftMouseUp)]
        self.assertEqual(buttons, [self.q.kCGEventLeftMouseDown, self.q.kCGEventLeftMouseUp])     # pressed once, released once, no extra click
        self.assertLess(kinds.index(self.q.kCGEventLeftMouseDragged), kinds.index(self.q.kCGEventLeftMouseUp))

    def test_peace_in_cursor_mode_right_clicks_once(self):
        self.enter_cursor()
        self.q.events.clear()
        self.show(4.0, "peace", y=0.4)
        kinds = self.q.kinds()
        self.assertEqual(kinds.count(self.q.kCGEventRightMouseDown), 1)
        self.assertEqual(kinds.count(self.q.kCGEventRightMouseUp), 1)

    def test_a_hand_that_is_not_pointing_leaves_the_pointer_alone(self):
        self.enter_cursor()
        self.q.events.clear()
        self.show(2.0, "open_hand", x=0.2, sweep=0.02)
        self.assertEqual(self.moves(), [])

    def test_stopping_while_dragging_lets_go_of_the_button(self):
        self.w._pinch_held = True
        self.w.stop()
        self.assertIn(self.q.kCGEventLeftMouseUp, self.q.kinds())
        self.assertFalse(self.w._pinch_held)


# ── the service on a Mac ──────────────────────────────────────────────────────

class TestServiceOnAMac(_OnAMac):

    def test_the_camera_process_is_started_through_the_backend(self):
        svc = svc_mod.GestureService()
        fake = MagicMock(pid=1234)
        with patch.object(svc_mod.subprocess, "Popen", return_value=fake) as popen, \
             patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", "/x/GIL"), \
             patch.dict(os.environ):
            os.environ.pop("GIL_FAKE_CAMERA", None)
            svc._launch_viewer()
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[:2], ["/x/GIL", "--camera-worker"])
        self.assertEqual(cmd[2:], ["--parent", str(os.getpid())])
        self.assertEqual(popen.call_args[1]["cwd"], None)

    def test_cannot_run_and_has_camera_ask_the_backend(self):
        with patch.object(sys, "frozen", True, create=True):
            self.assertEqual(svc_mod._cannot_run(), "")
        with patch.object(sys, "frozen", False, create=True), patch("importlib.util.find_spec", lambda n: None):
            self.assertIn("requirements-mac", svc_mod._cannot_run())
        self.assertTrue(svc_mod.has_camera())

    def test_a_worker_waiting_for_the_camera_box_is_not_killed_for_being_slow(self):
        svc = svc_mod.GestureService()
        svc._on = True
        popen = MagicMock()
        popen.poll.return_value = None
        svc._popen, svc._launched_at = popen, time.time() - 120          # way past START_GRACE
        with patch.object(svc_mod, "viewer_alive", lambda: False), \
             patch.object(svc_mod, "read_status", lambda: {"phase": "permission", "ts": time.time()}):
            svc._tick()
        popen.terminate.assert_not_called()
        with patch.object(svc_mod, "viewer_alive", lambda: False), patch.object(svc, "_launch_viewer"), \
             patch.object(svc_mod, "read_status", lambda: {"phase": "ready", "ts": time.time()}):
            svc._tick()
        popen.terminate.assert_called_once()                             # a genuinely stuck one still is

    def test_a_permission_message_older_than_a_few_seconds_does_not_count(self):
        with patch.object(svc_mod, "read_status", lambda: {"phase": "permission", "ts": time.time() - 30}):
            self.assertFalse(svc_mod.GestureService._waiting_for_user())
        with patch.object(svc_mod, "read_status", lambda: {}):
            self.assertFalse(svc_mod.GestureService._waiting_for_user())


# ── the hub on a Mac ──────────────────────────────────────────────────────────

class TestHubOnAMac(_OnAMac):

    def setUp(self):
        super().setUp()
        import gesture_hub
        self.hub = gesture_hub
        self.fake = MagicMock()
        self.fake.snapshot.return_value = {"on": False, "phase": "off"}
        self._hp = [patch.object(gesture_hub, "PORTS", (0,)),
                    patch.object(gesture_hub.gesture_service, "get", return_value=self.fake),
                    patch.object(gesture_hub.gesture_links, "installed_browsers", return_value=[])]
        for p in self._hp:
            p.start()
        self.port = gesture_hub.start_server()
        self.assertGreater(self.port, 0)

    def tearDown(self):
        self.hub.stop_server()
        for p in self._hp:
            p.stop()
        window._last_app[:] = []
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data:
            hdrs.setdefault("Content-Type", "application/json")
        c.request(method, path, body=data, headers=hdrs)
        r = c.getresponse()
        out = (r.status, r.read())
        c.close()
        return out

    def api(self, method, *args, headers=None):
        h = {"X-GIL": "1"} if headers is None else headers
        st, body = self.call("POST", "/api", {"method": method, "args": list(args)}, h)
        return st, (json.loads(body)["result"] if st == 200 else None)

    def test_the_setup_and_check_page_is_served(self):
        for route in ("/check", "/setup-check"):
            st, body = self.call("GET", route)
            self.assertEqual(st, 200, route)
            self.assertIn("Setup &amp; self-check".encode(), body)

    def test_state_says_this_is_a_mac_and_offers_only_what_a_mac_can_do(self):
        st, state = self.api("state")
        self.assertEqual((st, state["os"]), (200, "mac"))
        ids = {q["id"] for q in state["quick"]}
        self.assertTrue({"volume_up", "screenshot", "lock_screen"} <= ids)
        self.assertFalse(ids & {"dnd_toggle", "open_chat", "announce"})
        self.assertIn("Finder", [a["target"] for a in state["apps"]])

    def test_the_self_check_calls_work_and_need_the_same_header_as_everything_else(self):
        st, res = self.api("mac_state")
        self.assertEqual(st, 200)
        self.assertTrue(res["results"])
        self.assertIn("self-check report", res["report"])
        self.assertEqual(self.api("mac_state", headers={})[0], 403)
        self.assertTrue(self.api("mac_report")[1]["report"].startswith("G.I.L. for Mac — self-check report"))
        self.assertEqual(self.api("mac_mark", "try:volume_up", True)[1], {"ok": True})

    def test_a_button_on_the_page_reaches_the_mac(self):
        st, res = self.api("mac_do", "settings:camera")
        self.assertTrue(res["ok"])
        self.assertIn("Privacy_Camera", self.sys.ran("open")[-1][1])

    def test_an_unknown_call_is_refused(self):
        st, res = self.api("definitely_not_a_call")
        self.assertNotEqual(st, 500)
        self.assertFalse(isinstance(res, dict) and res.get("ok"))

    def test_the_window_is_a_chrome_app_window_when_chrome_is_there(self):
        with patch.object(links, "app_path", lambda b: Path("/Applications/Google Chrome.app") if b == "chrome" else None):
            self.assertTrue(self.hub._launch_app("http://127.0.0.1:8751/"))
        cmd = self.sys.ran("open")[-1]
        self.assertEqual(cmd[1:4], ["-na", "Google Chrome", "--args"])
        self.assertIn("--app=http://127.0.0.1:8751/", cmd)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in cmd))
        self.assertIs(self.hub.window_open(), False)
        self.assertTrue(self.hub._raise_window())
        self.assertEqual(self.sys.ran("open")[-1][1:], ["-a", "Google Chrome"])

    def test_edge_is_the_second_choice_and_the_normal_browser_the_last(self):
        with patch.object(links, "app_path", lambda b: Path("/x") if b == "edge" else None):
            self.assertTrue(self.hub._launch_app("http://127.0.0.1:8751/"))
        self.assertEqual(self.sys.ran("open")[-1][2], "Microsoft Edge")
        with patch.object(links, "app_path", lambda b: None):
            self.assertTrue(self.hub._launch_app("http://127.0.0.1:8751/"))
        self.assertEqual(self.sys.ran("open")[-1], [proc.OPEN, "http://127.0.0.1:8751/"])
        self.assertFalse(self.hub._raise_window())                       # nothing of ours to bring forward

    def test_a_failed_launch_says_so(self):
        self.sys.script["open"] = (1, "", "no such app")
        with patch.object(links, "app_path", lambda b: None):
            self.assertFalse(self.hub._launch_app("http://127.0.0.1:8751/"))

    def test_the_window_counts_as_open_while_a_page_is_connected(self):
        self.assertFalse(window.is_open())
        self.hub._clients.append(object())
        try:
            self.assertTrue(window.is_open())
            self.assertTrue(self.hub.window_open())
        finally:
            self.hub._clients.clear()


# ── the menu-bar app ──────────────────────────────────────────────────────────

class TestController(unittest.TestCase):

    def make(self, on=False):
        svc = MagicMock()
        svc.is_on.return_value = on
        svc.start.return_value, svc.stop.return_value = "on", "off"
        opened, copied, quits = [], [], []
        ctl = mac_app.Controller(svc, MagicMock(), lambda route, folder=None: opened.append((route, folder)) or True,
                                 lambda t: copied.append(t) or True, lambda: "REPORT", "/logs", lambda: quits.append(1))
        return ctl, svc, opened, copied, quits

    def test_the_title_in_the_menu_bar_says_what_is_going_on(self):
        T = mac_app.Controller.title_for
        self.assertEqual(T({"on": False}), "✋ Off")
        self.assertEqual(T({"on": True, "phase": "ready"}), "✋ On")
        self.assertEqual(T({"on": True, "phase": "starting"}), "✋ …")
        self.assertEqual(T({"on": True, "phase": "error"}), "✋ !")

    def test_status_lines_and_toggle_labels(self):
        S = mac_app.Controller
        self.assertEqual(S.status_line({"on": False}), "Gestures are off")
        self.assertIn("watching", S.status_line({"on": True, "phase": "ready"}))
        self.assertIn("No camera", S.status_line({"on": True, "phase": "error", "message": "No camera"}))
        self.assertEqual(S.status_line({"on": True, "phase": "starting", "message": "Waiting for the camera…"}),
                         "Waiting for the camera…")
        self.assertEqual(S.toggle_label({"on": True}), "Turn gestures off")
        self.assertEqual(S.toggle_label({"on": False}), "Turn gestures on")

    def test_toggle_turns_on_when_off_and_off_when_on(self):
        ctl, svc, *_ = self.make(on=False)
        self.assertEqual(ctl.toggle(), "on")
        ctl, svc, *_ = self.make(on=True)
        self.assertEqual(ctl.toggle(), "off")

    def test_menu_items_open_the_right_pages(self):
        ctl, svc, opened, copied, quits = self.make()
        ctl.open_setup_check()
        ctl.open_gesture_settings()
        ctl.open_gesture_settings(first_time=True)
        ctl.show_logs()
        self.assertEqual(opened, [("/check", None), ("/", None), ("/?setup=1", None), (None, "/logs")])
        ctl.copy_report()
        self.assertEqual(copied, ["REPORT"])

    def test_quit_stops_gestures_and_the_server_first_and_always_quits(self):
        ctl, svc, opened, copied, quits = self.make(on=True)
        svc.stop.side_effect = RuntimeError("x")
        ctl.hub.stop_server.side_effect = RuntimeError("y")
        ctl.quit()
        svc.stop.assert_called_once()
        ctl.hub.stop_server.assert_called_once()
        self.assertEqual(quits, [1])


class TestSingleInstanceAndStartup(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        if mac_app._lock_file is not None:
            mac_app._lock_file.close()
        mac_app._lock_file = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_second_copy_is_refused(self):
        fcntl = MagicMock()
        fcntl.LOCK_EX, fcntl.LOCK_NB = 2, 4
        with patch.dict(sys.modules, {"fcntl": fcntl}):
            self.assertTrue(mac_app.single_instance(self.tmp))
            fcntl.flock.assert_called_once()
            fcntl.flock.side_effect = BlockingIOError
            self.assertFalse(mac_app.single_instance(self.tmp))

    def test_startup_failures_are_shown_to_the_user_not_swallowed(self):
        logs = Path(self.tmp)
        with Sys() as s, patch.object(mac_app, "run_menu_app", side_effect=RuntimeError("kaput")), \
             patch.object(paths, "setup_environment", lambda: {"data": self.tmp, "logs": self.tmp}), \
             patch.object(paths, "logs_dir", lambda: logs):
            code = mac_app.main([])
        self.assertEqual(code, 1)
        dialog = s.ran("osascript")[0][2]
        self.assertIn("kaput", dialog)
        self.assertIn("display dialog", dialog)
        self.assertIn(self.tmp.replace("\\", "\\\\"), dialog)               # tells them where the log is
        self.assertIn("kaput", (logs / "crash.txt").read_text(encoding="utf-8"))

    def test_a_quote_in_an_error_cannot_break_out_of_the_dialog_script(self):
        with Sys() as s, patch.object(paths, "logs_dir", lambda: Path(self.tmp)):
            mac_app._fatal('bad "quote" and \\ backslash')
        script = s.ran("osascript")[0][2]
        self.assertIn('bad \\"quote\\" and \\\\ backslash', script)

    def test_the_first_argument_picks_the_job(self):
        with patch.object(cw, "main", return_value=7) as w, patch.object(paths, "setup_environment", lambda: {}):
            self.assertEqual(mac_app.main(["--camera-worker", "--parent", "1"]), 7)
        w.assert_called_once_with(["--camera-worker", "--parent", "1"])
        with patch.object(cli, "main", return_value=3):
            self.assertEqual(mac_app.main(["--self-check"]), 3)
            self.assertEqual(mac_app.main(["--version"]), 3)


class FakeRumps:
    """Just enough of `rumps` to run the menu-bar app's start-up code and press its buttons."""

    def __init__(self):
        self.timers, self.apps, self.quit_calls, self.ran = [], [], 0, False
        outer = self

        class MenuItem:
            def __init__(self, title, callback=None):
                self.title, self.callback = title, callback

        class Timer:
            def __init__(self, callback, interval):
                self.callback, self.interval, self.started = callback, interval, False
                outer.timers.append(self)

            def start(self):
                self.started = True

        class App:
            def __init__(self, name, title=None, quit_button="Quit", **kw):
                self.name, self.title, self.quit_button, self.menu = name, title, quit_button, None
                outer.apps.append(self)

            def run(self):
                outer.ran = True
        self.MenuItem, self.Timer, self.App = MenuItem, Timer, App

    def quit_application(self):
        self.quit_calls += 1


class TestMenuApp(_TempPrefs):
    """run_menu_app() start to finish with a fake menu library and a fake service."""

    def setUp(self):
        super().setUp()
        import gesture_hub
        self.hub = gesture_hub
        self.needs_setup, self.completion_hooks, self.session_starts = True, [], []
        self.rumps = FakeRumps()
        self.svc = MagicMock()
        self.svc.snapshot.return_value = {"on": False, "phase": "off", "message": "Gestures are off", "last": {}}
        self.svc.is_on.return_value = False
        self.svc.start.return_value, self.svc.stop.return_value = "on", "off"
        self.fcntl = MagicMock()
        self.fcntl.LOCK_EX, self.fcntl.LOCK_NB = 2, 4
        quick = cat.quick_for(True)
        self._p = [patch.object(paths, "setup_environment", lambda: {"data": str(self.tmp), "logs": str(self.tmp)}),
                   patch.object(paths, "logs_dir", lambda: self.tmp),
                   patch.dict(sys.modules, {"fcntl": self.fcntl}),
                   patch.object(gesture_hub, "start_server", return_value=8751),
                   patch.object(gesture_hub, "stop_server"),
                   patch.object(svc_mod, "get", return_value=self.svc),
                   patch.object(links, "app_path", lambda b: None),
                   patch.object(cat, "QUICK", quick), patch.object(cat, "QUICK_BY_ID", {q["id"]: q for q in quick}),
                   patch.dict(os.environ, {"GIL_SMOKE_SECONDS": "0.01"}),
                   patch.object(setup_flow, "needs_setup", lambda: self.needs_setup),
                   patch.object(setup_flow, "_on_complete", self.completion_hooks),
                   patch.object(session_mod.Session, "start", lambda sess: self.session_starts.append(1) or True)]
        for p in self._p:
            p.start()
        self.sys = Sys(rumps=self.rumps, run={"osascript": VOLUME})
        self.sys.__enter__()

    def tearDown(self):
        self.sys.__exit__(None, None, None)
        for p in reversed(self._p):
            p.stop()
        if mac_app._lock_file is not None:
            mac_app._lock_file.close()
        mac_app._lock_file = None
        super().tearDown()

    def start(self):
        self.assertEqual(mac_app.run_menu_app([]), 0)
        self.assertTrue(self.rumps.ran)
        return self.rumps.apps[0]

    @staticmethod
    def titles(app):
        return [m.title for m in app.menu if m is not None]

    def test_the_menu_has_everything_a_person_needs(self):
        app = self.start()
        self.assertEqual(self.titles(app), [
            "Starting…", "Open the chat", "Wake G.I.L.  (Ctrl+Shift+G)", "Silence G.I.L.'s voice", "Sign in…",
            "Gestures are off", "Turn gestures on", "Choose what each gesture does…",
            "Setup guide…", "Setup & self-check…", "Check for updates…",
            "Send a problem report…", "Copy report (to paste in a message)", "Show the log folder", "Quit G.I.L."])
        self.assertEqual(app.title, "◈ …")
        self.assertIsNone(app.quit_button)                                # we have our own Quit, which shuts the camera first

    def test_the_icon_follows_the_service_and_the_smoke_run_ends_itself(self):
        app = self.start()
        timer = self.rumps.timers[0]
        self.assertTrue(timer.started)
        self.svc.snapshot.return_value = {"on": True, "phase": "ready", "message": "Gestures on", "last": {}}
        time.sleep(0.05)
        timer.callback(None)
        self.assertEqual(app.title, "◈ … ✋")                              # G.I.L. not signed in yet; the hand camera is on
        self.assertEqual(app.toggle_item.title, "Turn gestures off")
        self.assertIn("watching", app.gesture_item.title)
        self.assertEqual(app.status_item.title, "Starting…")
        self.assertFalse(app.signin_item.hidden)                           # not signed in: the menu offers it
        self.assertEqual(self.rumps.quit_calls, 1)                        # GIL_SMOKE_SECONDS: used by the build's smoke test

    def test_a_broken_snapshot_does_not_kill_the_menu(self):
        self.start()
        self.svc.snapshot.side_effect = RuntimeError("x")
        self.rumps.timers[0].callback(None)                               # must not raise

    def test_buttons_do_what_they_say(self):
        app = self.start()
        item = {m.title: m for m in app.menu if m is not None}
        item["Turn gestures on"].callback(None)
        self.assertTrue(wait_for(lambda: self.svc.start.called))
        item["Setup & self-check…"].callback(None)
        self.assertTrue(wait_for(lambda: any(c[-1] == "http://127.0.0.1:8751/check" for c in self.sys.ran("open"))))
        item["Setup guide…"].callback(None)
        self.assertTrue(wait_for(lambda: any(c[-1] == "http://127.0.0.1:8751/setup" for c in self.sys.ran("open"))))
        item["Choose what each gesture does…"].callback(None)
        self.assertTrue(wait_for(lambda: any(c[-1] == "http://127.0.0.1:8751/" for c in self.sys.ran("open"))))
        item["Show the log folder"].callback(None)
        self.assertEqual(self.sys.ran("open")[-1][1], str(self.tmp))
        item["Copy report (to paste in a message)"].callback(None)
        self.assertTrue(self.sys.ran("pbcopy"))
        before = len(self.sys.ran("pbcopy"))
        item["Send a problem report…"].callback(None)                    # asks what went wrong, makes the file, copies it, shows it
        self.assertTrue(wait_for(lambda: len(self.sys.ran("pbcopy")) > before))
        self.assertTrue(wait_for(lambda: any(c[1:2] == ["-R"] for c in self.sys.ran("open"))))
        item["Sign in…"].callback(None)
        self.assertTrue(wait_for(lambda: self.session_starts))
        item["Quit G.I.L."].callback(None)
        self.svc.stop.assert_called()
        self.hub.stop_server.assert_called()
        self.assertEqual(self.rumps.quit_calls, 1)

    def test_first_time_it_shows_the_setup_guide_and_starts_g_i_l_when_it_is_finished(self):
        os.environ.pop("GIL_SMOKE_SECONDS")
        with patch.object(mac_app.threading, "Timer") as timer:
            self.start()
        timer.assert_called_once()
        self.assertEqual(timer.call_args[0][0], 1.5)
        self.assertEqual(self.session_starts, [])                         # nobody is signed in yet
        self.assertEqual(len(self.completion_hooks), 1)                   # …but finishing the setup starts G.I.L.
        self.completion_hooks[0]()
        self.assertEqual(self.session_starts, [1])

    def test_after_the_setup_it_signs_in_and_starts_straight_away(self):
        os.environ.pop("GIL_SMOKE_SECONDS")
        self.needs_setup = False
        with patch.object(mac_app.threading, "Timer") as timer:
            self.start()
        timer.assert_not_called()
        self.assertEqual(self.session_starts, [1])
        self.assertEqual(self.completion_hooks, [])

    def test_opened_by_the_mac_at_login_it_does_not_pop_the_chat_up(self):
        os.environ.pop("GIL_SMOKE_SECONDS")
        self.needs_setup = False
        seen = {}
        real = session_mod.Session.__init__

        def spy(sess, *a, **k):
            seen.update(k)
            real(sess, *a, **k)
        with patch.object(session_mod.Session, "__init__", spy):
            self.assertEqual(mac_app.run_menu_app(["--login"]), 0)
        self.assertFalse(seen["open_chat_at_start"])

    def test_a_second_copy_says_so_and_stops(self):
        self.fcntl.flock.side_effect = BlockingIOError
        self.assertEqual(mac_app.run_menu_app([]), 0)
        self.assertIn("already running", self.sys.ran("osascript")[0][2])
        self.assertFalse(self.rumps.apps)

    def test_a_missing_menu_library_is_explained(self):
        self.sys.__exit__(None, None, None)
        self.sys = Sys(run={"osascript": VOLUME})                          # no rumps
        self.sys.__enter__()
        self.assertEqual(mac_app.run_menu_app([]), 1)
        self.assertIn("menu-bar library", self.sys.ran("osascript")[0][2])


if __name__ == "__main__":
    unittest.main()
