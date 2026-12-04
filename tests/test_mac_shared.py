"""
The Mac branches added to the shared modules (screen capture, shell commands, opening files, the 3D studio, the spatial
commands, the camera window, Vigil's window and lock, Spotify, Tailscale, the error-fixer's blocklist…). macOS is faked;
nothing here touches the real screen, camera or a real command. Each test also pins the other half of the promise:
what Windows does must not change.
"""
import ast, importlib, os, re, shutil, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gilplat
from mac import desktop, permissions, proc
from tests.macfakes import Sys

ROOT = Path(__file__).resolve().parent.parent
GRANTED, DENIED = permissions.GRANTED, permissions.DENIED


# ── the platform seam ─────────────────────────────────────────────────────────

class TestPlatformSeam(unittest.TestCase):
    def test_a_mac_runs_shell_commands_in_a_zsh_login_shell_and_windows_in_powershell(self):
        with patch.object(gilplat, "IS_MAC", True):
            self.assertEqual(gilplat.shell_argv("ls -la"), ["/bin/zsh", "-lc", "ls -la"])
        with patch.object(gilplat, "IS_MAC", False):
            self.assertEqual(gilplat.shell_argv("dir"), ["powershell", "-NoProfile", "-NonInteractive", "-Command", "dir"])

    def test_opening_a_path_goes_to_the_mac_opener_or_to_windows(self):
        with patch.object(gilplat, "IS_MAC", True), patch.object(desktop, "open_path", return_value=True) as op:
            self.assertTrue(gilplat.open_path(Path("/tmp/a b.html")))
        op.assert_called_once_with(str(Path("/tmp/a b.html")))
        with patch.object(gilplat, "IS_MAC", False), patch.object(os, "startfile", create=True) as sf:
            self.assertTrue(gilplat.open_path("C:/x.html"))
            sf.assert_called_once_with("C:/x.html")
        with patch.object(gilplat, "IS_MAC", False), patch.object(os, "startfile", create=True, side_effect=OSError):
            self.assertFalse(gilplat.open_path("C:/nope"))                    # never raises, says it didn't work

    def test_a_screen_picture_comes_from_the_mac_grabber_or_from_pil(self):
        marker = object()
        with patch.object(gilplat, "IS_MAC", True), patch.object(desktop, "grab", return_value=marker) as g:
            self.assertIs(gilplat.grab_screen((1, 2, 3, 4)), marker)
        g.assert_called_once_with((1, 2, 3, 4))
        fake = SimpleNamespace(grab=MagicMock(return_value="pic"))
        with patch.object(gilplat, "IS_MAC", False), patch.dict(sys.modules, {"PIL.ImageGrab": fake}), \
                patch("PIL.ImageGrab", fake, create=True):
            self.assertEqual(gilplat.grab_screen(), "pic")
            self.assertEqual(gilplat.grab_screen((0, 0, 5, 5)), "pic")
        self.assertEqual(fake.grab.call_args_list[-1].kwargs, {"bbox": (0, 0, 5, 5)})


# ── seeing the screen, the front window, idle time ────────────────────────────

def _png_writer(width, height):
    """A fake `screencapture` that really writes a picture where it was told to."""
    from PIL import Image

    def _run(cmd):
        Image.new("RGB", (width, height), (10, 20, 30)).save(str(cmd[-1]), "PNG")
        return (0, "", "")
    return _run


class TestScreenAndIdle(unittest.TestCase):
    def setUp(self):
        self._p = [patch.object(permissions, "host_name", lambda: "G.I.L.")]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()

    def test_the_whole_screen_is_returned_as_a_picture(self):
        with patch.object(permissions, "screen_recording_status", lambda: GRANTED), \
                Sys(run={"screencapture": _png_writer(400, 200)}) as s:
            img = desktop.grab()
        self.assertEqual(img.size, (400, 200))
        self.assertEqual(s.ran("screencapture")[0][1], "-x")

    def test_a_retina_screen_is_cropped_in_pixels_not_points(self):
        with patch.object(permissions, "screen_recording_status", lambda: GRANTED), \
                patch.object(desktop, "system_screen_size", lambda: (100, 50)), \
                Sys(run={"screencapture": _png_writer(200, 100)}):                 # 2 pixels per point
            img = desktop.grab((10, 10, 40, 30))
        self.assertEqual(img.size, (60, 40))

    def test_a_crop_never_runs_off_the_picture(self):
        with patch.object(permissions, "screen_recording_status", lambda: GRANTED), \
                patch.object(desktop, "system_screen_size", lambda: (100, 50)), \
                Sys(run={"screencapture": _png_writer(100, 50)}):
            img = desktop.grab((-20, -20, 500, 500))
        self.assertEqual(img.size, (100, 50))

    def test_without_screen_recording_it_asks_once_and_says_what_to_do(self):
        asked = []
        with patch.object(permissions, "screen_recording_status", lambda: DENIED), \
                patch.object(permissions, "request_screen_recording", lambda: asked.append(1)), Sys() as s:
            with self.assertRaises(OSError) as cm:
                desktop.grab()
        self.assertIn("Screen Recording", str(cm.exception))
        self.assertIn("G.I.L.", str(cm.exception))
        self.assertEqual(asked, [1])
        self.assertEqual(s.ran("screencapture"), [])                         # nothing was captured behind the person's back

    def test_a_failed_capture_is_a_plain_sentence_and_leaves_no_temp_file(self):
        before = set(os.listdir(tempfile.gettempdir()))
        with patch.object(permissions, "screen_recording_status", lambda: GRANTED), \
                Sys(run={"screencapture": (1, "", "no")}):
            with self.assertRaises(OSError) as cm:
                desktop.grab()
        self.assertIn("picture of the screen", str(cm.exception))
        self.assertFalse([f for f in set(os.listdir(tempfile.gettempdir())) - before if f.startswith("gil_screen_")])

    def test_the_front_window_is_the_apps_biggest_normal_window(self):
        from tests.test_mac_desktop import NamedApp, appkit, quartz
        win = [{"kCGWindowOwnerPID": 9, "kCGWindowLayer": 25, "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1440, "Height": 24},
                "kCGWindowName": "menu"},
               {"kCGWindowOwnerPID": 4, "kCGWindowLayer": 0, "kCGWindowBounds": {"X": 5, "Y": 6, "Width": 500, "Height": 300},
                "kCGWindowName": "other app"},
               {"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600},
                "kCGWindowName": "Report.docx"}]
        with Sys(appkit=appkit([NamedApp("Pages", pid=9)], front=NamedApp("Pages", pid=9)), quartz=quartz(win)):
            self.assertEqual(desktop.foreground_window(), ((100, 50, 900, 650), "Report.docx"))

    def test_a_tiny_or_missing_window_is_not_a_screenshot_target(self):
        from tests.test_mac_desktop import NamedApp, appkit, quartz
        tiny = [{"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 20, "Height": 20},
                 "kCGWindowName": "dot"}]
        with Sys(appkit=appkit([], front=NamedApp("X", pid=9)), quartz=quartz(tiny)):
            self.assertEqual(desktop.foreground_window(), (None, "dot"))
        with Sys(appkit=appkit([], front=NamedApp("X", pid=9)), quartz=quartz([])):
            self.assertEqual(desktop.foreground_window(), (None, ""))
        with Sys():                                                          # no Quartz at all
            self.assertEqual(desktop.foreground_window(), (None, ""))

    def test_idle_time_is_read_from_the_systems_nanosecond_counter(self):
        out = '    | |   "HIDIdleTime" = 4500000000\n    | |   "other" = 1\n'
        with Sys(run={"ioreg": (0, out, "")}):
            self.assertAlmostEqual(desktop.idle_seconds(), 4.5)
        with Sys(run={"ioreg": (0, "nothing useful", "")}):
            self.assertEqual(desktop.idle_seconds(), 0.0)
        with Sys(run={"ioreg": (1, "", "boom")}):
            self.assertEqual(desktop.idle_seconds(), 0.0)


# ── the camera window ─────────────────────────────────────────────────────────

class TestMacCameraWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.frame = self.tmp / "frame.jpg"
        import eyes
        self.svc = MagicMock()
        self._p = [patch.object(eyes, "_FRAME_FILE", self.frame),
                   patch("gesture_service.get", return_value=self.svc)]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _window(self, on_close=None):
        from mac.camera_window import CameraWindow
        return CameraWindow(on_close=on_close)

    def test_opening_it_turns_the_camera_on_only_for_as_long_as_it_asked(self):
        w = self._window()
        self.svc.start.assert_called_once_with(implicit=True)
        w.close()
        self.svc.camera_window_closed.assert_called_once_with()
        self.assertFalse(w.is_alive())

    def test_it_streams_when_pictures_are_fresh_and_not_when_they_are_old(self):
        w = self._window()
        try:
            self.assertFalse(w.is_streaming())
            self.assertTrue(w.is_alive())                                     # still within the first seconds
            self.frame.write_bytes(b"x" * 2000)
            self.assertTrue(w.is_streaming())
            self.assertTrue(w.bring_to_front())
            old = time.time() - 30
            os.utime(self.frame, (old, old))
            self.assertFalse(w.is_streaming())
            self.assertFalse(w.bring_to_front())
        finally:
            w.close()

    def test_the_current_picture_is_the_file_the_camera_writes(self):
        self.frame.write_bytes(b"J" * 5000)
        w = self._window()
        try:
            self.assertEqual(w.get_current_frame(), b"J" * 5000)
        finally:
            w.close()

    def test_a_dead_window_never_reports_itself_alive_after_close(self):
        self.frame.write_bytes(b"x" * 2000)
        w = self._window()
        w.close()
        self.assertFalse(w.is_alive())

    def test_eyes_uses_it_on_a_mac_and_keeps_its_own_class_on_windows(self):
        src = (ROOT / "eyes.py").read_text(encoding="utf-8-sig")
        self.assertRegex(src, r"if _IS_MAC:\s*\n\s*from mac\.camera_window import CameraWindow")


# ── commands the assistant runs, and what it will never run ───────────────────

class TestShellCommands(unittest.TestCase):
    def test_the_code_agents_run_tool_uses_the_platform_shell(self):
        import code_agent
        done = SimpleNamespace(stdout="hello\n", stderr="", returncode=0)
        with patch.object(gilplat, "IS_MAC", True), patch.object(code_agent.subprocess, "run", return_value=done) as run:
            self.assertEqual(code_agent._t_run("echo hello"), "[exit 0]\nhello")
        self.assertEqual(run.call_args.args[0], ["/bin/zsh", "-lc", "echo hello"])
        with patch.object(gilplat, "IS_MAC", False), patch.object(code_agent.subprocess, "run", return_value=done) as run:
            code_agent._t_run("echo hello")
        self.assertEqual(run.call_args.args[0][:4], ["powershell", "-NoProfile", "-NonInteractive", "-Command"])

    def test_a_timeout_is_explained_to_the_model_not_raised(self):
        import code_agent, subprocess
        with patch.object(code_agent.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertIn("exceeded", code_agent._t_run("sleep 99"))

    def test_the_error_fixer_blocks_what_is_destructive_on_a_mac_only_on_a_mac(self):
        import error_fixer
        mac_only = ["sudo rm thing", "rm -rf $HOME/Documents", "diskutil eraseDisk JHFS+ X disk2", "csrutil disable",
                    "tmutil delete -d / ", "sudo launchctl unload x", "defaults delete com.apple.dock", "rm -rf /Users/dad"]
        try:
            with patch.object(gilplat, "IS_MAC", True):
                importlib.reload(error_fixer)
                for cmd in mac_only:
                    self.assertTrue(error_fixer.is_blocked(cmd), cmd)
                self.assertFalse(error_fixer.is_blocked("brew install ffmpeg"))
                self.assertFalse(error_fixer.is_blocked("python3 -m pip install requests"))
                self.assertTrue(error_fixer.is_blocked("rm -rf /"))                 # the shared ones are still there
                self.assertIn("macOS", error_fixer._ANALYZE_SYSTEM)
                self.assertNotIn("Windows 11", error_fixer._ANALYZE_SYSTEM)
        finally:
            importlib.reload(error_fixer)
        if not gilplat.IS_MAC:                                                      # (on a real Mac it is the Mac's, rightly)
            self.assertIn("Windows", error_fixer._ANALYZE_SYSTEM)                   # untouched on Windows
        self.assertFalse(error_fixer.is_blocked("brew install ffmpeg"))

    def test_the_error_fixer_runs_fixes_through_the_platform_shell(self):
        import error_fixer
        done = SimpleNamespace(stdout="ok", stderr="", returncode=0)
        with patch.object(gilplat, "IS_MAC", True), patch.object(error_fixer.subprocess, "run", return_value=done) as run:
            out = error_fixer.execute(["echo hi"])
        self.assertEqual(run.call_args.args[0], ["/bin/zsh", "-lc", "echo hi"])
        self.assertEqual(out[0][0], "echo hi")
        self.assertTrue(out[0][1])


# ── opening things ────────────────────────────────────────────────────────────

class TestOpening(unittest.TestCase):
    def test_the_chat_opens_files_through_the_mac_opener_and_still_through_startfile_on_windows(self):
        import chat_web
        opened = []
        with patch.object(gilplat, "IS_MAC", True), patch.object(desktop, "open_path", lambda p: opened.append(p) or True):
            chat_web.WebChat._rpc_open_path(None, " /Users/dad/Desktop/x.pdf ")
        self.assertEqual(opened, ["/Users/dad/Desktop/x.pdf"])
        with patch.object(gilplat, "IS_MAC", False), patch.object(os, "startfile", create=True) as sf:
            chat_web.WebChat._rpc_open_path(None, " C:/x.pdf ")
            sf.assert_called_once_with("C:/x.pdf")
        with patch("webbrowser.open") as wb:
            chat_web.WebChat._rpc_open_path(None, "https://example.com")
        wb.assert_called_once_with("https://example.com")

    def test_a_project_opens_in_a_terminal_window_on_a_mac(self):
        import action_handlers
        d = Path(tempfile.mkdtemp())
        try:
            desk = d / "Desktop"
            (desk / "Garden Planner").mkdir(parents=True)
            seen = {}
            with patch.object(Path, "home", classmethod(lambda cls: d)), patch.object(sys, "platform", "darwin"), \
                    patch.object(desktop, "open_terminal", lambda cmd, cwd=None: seen.update(cmd=cmd, cwd=cwd) or True):
                action_handlers.handle_prompt_project("garden | what's next? it's $HOME & `date`")
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(Path(seen["cwd"]).name, "Garden Planner")
        self.assertIn("claude -p --continue --dangerously-skip-permissions", seen["cmd"])
        self.assertIn("echo ", seen["cmd"])
        self.assertNotIn('"what', seen["cmd"])                                       # quoted for the shell, not pasted raw
        self.assertIn("'", seen["cmd"])

    def test_the_3d_studio_uses_standard_file_addresses_on_a_mac_and_the_old_shape_on_windows(self):
        import studio3d
        p = Path(tempfile.mkdtemp()) / "a b.html"
        p.write_text("x")
        try:
            with patch.object(sys, "platform", "darwin"):
                url = studio3d._file_url(p)
            self.assertTrue(url.startswith("file:///") and "a%20b.html" in url)
            self.assertNotIn("file:////", url)
            with patch.object(sys, "platform", "win32"):
                self.assertEqual(studio3d._file_url("C:\\Users\\x\\a.html"), "file:///C:/Users/x/a.html")
        finally:
            shutil.rmtree(p.parent, ignore_errors=True)

    def test_the_3d_studio_opens_its_page_in_the_default_browser_on_a_mac(self):
        import studio3d
        opened = []
        with patch.object(sys, "platform", "darwin"), patch.object(gilplat, "IS_MAC", True), \
                patch.object(desktop, "open_path", lambda p: opened.append(p) or True), \
                patch.object(studio3d.subprocess, "Popen", side_effect=AssertionError("no pywebview/Edge on a Mac")):
            studio3d._open_app_window("/Users/dad/3d/x.html")
        self.assertEqual(opened, ["/Users/dad/3d/x.html"])

    def test_the_3d_studio_falls_back_to_the_browser_if_the_opener_fails(self):
        import studio3d
        with patch.object(sys, "platform", "darwin"), patch.object(gilplat, "IS_MAC", True), \
                patch.object(desktop, "open_path", lambda p: False), patch("webbrowser.open") as wb:
            studio3d._open_app_window("/Users/dad/3d/x.html")
        wb.assert_called_once()


class TestSpatialOnAMac(unittest.TestCase):
    def setUp(self):
        import spatial
        self.spatial = spatial
        self.svc = MagicMock()
        self.svc.start.return_value = "Hand camera on."
        self.svc.stop.return_value = "Off."
        self.svc.is_on.return_value = False
        self._p = [patch.object(spatial, "IS_MAC", True), patch("gesture_service.get", return_value=self.svc)]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()

    def test_hands_turn_the_hand_camera_on_and_off(self):
        ok, msg = self.spatial.start()
        self.assertTrue(ok)
        self.assertIn("Hand gestures on", msg)
        self.svc.start.assert_called_once_with()
        ok, msg = self.spatial.stop()
        self.assertTrue(ok)
        self.assertIn("Hand gestures off", msg)
        self.svc.is_on.return_value = True
        self.assertTrue(self.spatial.is_running())
        ok, msg = self.spatial.toggle()
        self.assertIn("off", msg)

    def test_a_camera_that_fails_to_start_is_reported_not_raised(self):
        self.svc.start.side_effect = RuntimeError("no camera")
        ok, msg = self.spatial.start()
        self.assertFalse(ok)
        self.assertIn("no camera", msg)

    def test_the_floating_workspace_says_plainly_it_is_not_on_a_mac(self):
        for fn in (self.spatial.open_workspace, self.spatial.scan_hands):
            ok, msg = fn()
            self.assertFalse(ok)
            self.assertIn("Windows", msg)
            self.assertIn("/hands", msg)
        ok, msg = self.spatial.close_workspace()
        self.assertTrue(ok)
        self.assertIn("nothing to close", msg)

    def test_nothing_is_launched_as_a_process(self):
        with patch.object(self.spatial.subprocess, "Popen", side_effect=AssertionError("no subprocess on a Mac")):
            self.spatial.start()
            self.spatial.open_workspace()
            self.spatial.scan_hands()


# ── Spotify, Tailscale, Vigil ─────────────────────────────────────────────────

class TestSpotifyAndTailscale(unittest.TestCase):
    def test_spotify_starts_in_the_background_on_a_mac(self):
        import spotify_control
        with patch.object(gilplat, "IS_MAC", True), Sys(run={"open": (0, "", "")}) as s:
            self.assertTrue(spotify_control._launch_spotify_silent())
        self.assertEqual(s.ran("open")[0][1:], ["-g", "-a", "Spotify"])
        with patch.object(gilplat, "IS_MAC", True), Sys(run={"open": (1, "", "no such app")}):
            self.assertFalse(spotify_control._launch_spotify_silent())

    def test_tailscale_is_found_in_the_places_a_mac_keeps_it(self):
        import tailscale_link
        app = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        with patch("shutil.which", return_value=None), patch("os.path.isfile", lambda p: p == app):
            self.assertEqual(tailscale_link._exe(), app)
        with patch("shutil.which", return_value=None), patch("os.path.isfile", lambda p: p == "/opt/homebrew/bin/tailscale"):
            self.assertEqual(tailscale_link._exe(), "/opt/homebrew/bin/tailscale")
        with patch("shutil.which", return_value=None), patch("os.path.isfile", lambda p: False):
            self.assertEqual(tailscale_link._exe(), "")

    def test_tailscale_download_links_point_to_the_mac_download_on_a_mac(self):
        src = (ROOT / "tailscale_link.py").read_text(encoding="utf-8-sig")
        self.assertIn('sys.platform == "darwin"', src)
        self.assertIn("tailscale.com/download/mac", src)


class TestVigilOnAMac(unittest.TestCase):
    def setUp(self):
        import vigil_chat
        self.v = vigil_chat
        self.tmp = Path(tempfile.mkdtemp())
        self._p = [patch.object(sys, "platform", "darwin"), patch.object(vigil_chat, "_gil_data", lambda: self.tmp),
                   patch.object(vigil_chat, "_mutex", None)]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in reversed(self._p):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_idle_time_comes_from_the_mac(self):
        with patch.object(self.v, "CLOUD", False), patch.object(desktop, "idle_seconds", lambda: 42.0):
            self.assertEqual(self.v.idle_seconds(), 42.0)

    def test_the_chat_window_is_a_chromeless_window_or_the_default_browser(self):
        from mac import window
        handle = object()
        with patch.object(window, "launch_window", return_value=handle) as lw:
            self.assertTrue(self.v.launch_app("http://127.0.0.1:1/"))
        self.assertEqual(lw.call_args.args[0], "http://127.0.0.1:1/")
        self.assertEqual(lw.call_args.kwargs.get("size"), (480, 860))
        with patch.object(window, "launch_window", return_value=None), \
                patch.object(window, "open_in_default_browser", return_value=True) as od:
            self.assertTrue(self.v.launch_app("http://127.0.0.1:1/"))
        od.assert_called_once_with("http://127.0.0.1:1/")

    def test_there_are_no_window_titles_to_search_so_no_window_handle(self):
        self.assertEqual(self.v._find_window(), 0)
        self.assertFalse(self.v._raise_window())

    def test_only_one_host_at_a_time_through_a_lock_file(self):
        calls = []

        def flock(handle, how):
            calls.append(how)
            if len(calls) > 1:
                raise OSError("locked")
        fake = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=flock)
        with patch.dict(sys.modules, {"fcntl": fake}):
            self.assertTrue(self.v._claim_host())
            self.assertTrue(self.v._claim_host())                             # already ours
            first = self.v._mutex
            self.assertIsNotNone(first)
            self.v._mutex = None
            self.assertFalse(self.v._claim_host())                            # someone else holds it
            self.v._mutex = first
            self.v.stop_hosting()
        self.assertIsNone(self.v._mutex)
        self.assertTrue(first.closed)
        self.assertEqual(calls[0], 2 | 4)

    def test_no_windows_protocol_is_registered(self):
        with patch.dict(sys.modules, {"winreg": None}):                         # importing it would fail
            self.v._register_protocol()


# ── the report is safe to paste into a message ───────────────────────────────

class TestReportRedaction(unittest.TestCase):
    def test_keys_tokens_passwords_and_emails_are_blanked(self):
        from mac import checks
        secrets_in = {
            "a Groq key": "using gsk_" + "A1b2C3d4" * 6,
            "a Claude key": "key sk-ant-api03-" + "Zz9" * 14,
            "an OpenRouter key": "sk-or-v1-" + "ab12" * 10,
            "a Tavily key": "tvly-" + "x7Y" * 10,
            "a GitHub token": "ghp_" + "Q1w2E3" * 6,
            "a bearer header": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature",
            "a password": "login failed, password: hunter2hunter2",
            "a token pair": "refresh token=1//0gAbCdEfGhIjKlMnOp",
            "an email": "Google account: dad.smith+gil@example.com connected",
            "a long unknown token": "id " + "a1" * 25,
        }
        for what, line in secrets_in.items():
            out = checks.redact(line)
            for needle in ("A1b2C3d4", "Zz9Zz9", "ab12ab12", "x7Yx7Y", "Q1w2E3Q1", "eyJhbGci", "hunter2", "1//0gAbCd",
                           "dad.smith", "a1a1a1a1"):
                self.assertNotIn(needle, out, f"{what}: {out}")
            self.assertIn("hidden", out, what)

    def test_ordinary_report_lines_are_left_alone(self):
        from mac import checks
        for line in ("[OK  ] Camera: Allowed for “G.I.L.”. (asked and allowed)",
                     "Mac: macOS 14.5 Sonoma · MacBookPro18,3 · Apple M1 Pro · 16 GB · app build: arm64",
                     "Parts: opencv 4.9.0 · mediapipe 0.10.21 · numpy 1.26.4",
                     "2026-12-03 10:21:07 INFO GIL.mac.app: G.I.L. for Mac starting (frozen=True)",
                     "/Users/dad/Library/Application Support/GIL/gesture_prefs.json",
                     "Groq key saved (gsk_…ab12)."):
            self.assertEqual(checks.redact(line), line, line)

    def test_the_whole_report_is_redacted_including_the_log_tail(self):
        from mac import checks
        with patch.object(checks, "_log_tail", lambda lines=25: "oops key gsk_" + "Z9y8X7w6" * 6 + " for dad@example.com"):
            text = checks.report_text([], include_log=True)
        self.assertIn("last lines of the log", text)
        self.assertNotIn("Z9y8X7w6", text)
        self.assertNotIn("dad@example.com", text)


# ── every shared module can be imported on a Mac ──────────────────────────────

class TestImportsOnAMac(unittest.TestCase):
    def test_every_shared_module_imports_when_the_windows_parts_do_not_exist(self):
        """A separate process pretends to be a Mac (sys.platform, no ctypes.windll, no winreg/msvcrt/winsound/tkinter/win32…)
        and imports every module the Mac app can reach: a Windows-only call at the top of a file would crash the app at start."""
        import json, subprocess
        tmp = tempfile.mkdtemp()
        try:
            env = dict(os.environ, GIL_DATA_DIR=tmp, GIL_LOG_DIR=tmp)
            done = subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "mac_import_sim.py"), str(ROOT)],
                                  capture_output=True, text=True, timeout=240, env=env)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        result = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(result["bad"], [])
        self.assertGreater(result["modules"], 100)


# ── errors nobody caught reach the log ────────────────────────────────────────

class TestUncaughtErrorsAreLogged(unittest.TestCase):
    def test_a_crash_in_a_background_thread_is_written_to_the_log(self):
        import logging, threading
        from mac import app
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record)
        log = logging.getLogger("gil_test_uncaught")
        log.setLevel(logging.DEBUG)
        handler = Grab()
        log.addHandler(handler)
        old_thread_hook, old_main_hook = threading.excepthook, sys.excepthook
        try:
            app.install_error_logging(log)

            def boom():
                raise ValueError("the sky fell")
            t = threading.Thread(target=boom, name="GIL-Test")
            t.start()
            t.join()
            self.assertEqual(len(records), 1)
            self.assertIn("GIL-Test", records[0].getMessage())
            self.assertIn("the sky fell", records[0].getMessage())
            self.assertIsNotNone(records[0].exc_info)                       # the whole traceback is kept
            records.clear()

            def quiet():
                raise SystemExit(0)                                         # a thread that simply ends is not an error
            t = threading.Thread(target=quiet)
            t.start()
            t.join()
            self.assertEqual(records, [])
        finally:
            threading.excepthook, sys.excepthook = old_thread_hook, old_main_hook
            log.removeHandler(handler)


# ── a guard against the Windows-only calls creeping back in ───────────────────

class TestNoUnguardedWindowsCalls(unittest.TestCase):
    """Every Windows-only attribute or import in a module a Mac runs must sit behind a platform check (or in a try)."""
    BAD_ATTR = {"CREATE_NO_WINDOW", "DETACHED_PROCESS", "CREATE_NEW_CONSOLE", "CREATE_NEW_PROCESS_GROUP", "STARTUPINFO",
                "STARTF_USESHOWWINDOW", "startfile", "windll", "WinDLL"}
    BAD_MOD = {"winreg", "msvcrt", "win32gui", "win32con", "win32api", "win32process"}
    WINDOWS_ONLY = {"gui.py", "main.py", "camera_viewer.py", "watcher.py", "build.py", "gilplat.py"}
    GUARD = re.compile(r"IS_MAC|_IS_MAC|darwin|win32|gesture_platform|\.backend\(\)|plat\b|getattr\(subprocess|os\.name|IS_WIN"
                       r"|try:|except ImportError")
    # looked at one by one: each is either behind a check the pattern can't see, or reached only on Windows.
    REVIEWED = {("eyes.py", "__init__"), ("eyes.py", "bring_to_front"),   # the Windows class; a Mac gets mac.camera_window.CameraWindow
                ("gesture_badge.py", "_hwnd"), ("gesture_badge.py", "_style_window"),
                ("gesture_badge.py", "_keep_on_top"),                       # the Tk badge; a Mac draws its own (mac/overlay.py)
                ("spotify_control.py", "_find_spotify_exe"),                    # only called after the Mac branch returned
                ("vigil_chat.py", "_raise_window")}                             # _find_window() is 0 on a Mac, so it returns first

    def test_shared_modules_do_not_reach_for_windows_apis_unguarded(self):
        problems = []
        for path in sorted(ROOT.glob("*.py")):
            if path.name.startswith("_") or path.name in self.WINDOWS_ONLY or path.name.startswith("spatial_"):
                continue
            src = path.read_text(encoding="utf-8-sig")
            lines = src.splitlines()
            tree = ast.parse(src)
            funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

            def owner(lineno):
                best = None
                for fn in funcs:
                    if fn.lineno <= lineno <= fn.end_lineno and (best is None or fn.lineno > best.lineno):
                        best = fn
                return best
            for n in ast.walk(tree):
                hit = None
                if isinstance(n, ast.Attribute) and n.attr in self.BAD_ATTR:
                    hit = n.attr
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    names = ([a.name.split(".")[0] for a in n.names] if isinstance(n, ast.Import)
                             else [(n.module or "").split(".")[0]])
                    hit = next((("import " + x) for x in names if x in self.BAD_MOD), None)
                if not hit:
                    continue
                fn = owner(n.lineno)
                seg = ("\n".join(lines[fn.lineno - 1:n.lineno]) if fn
                       else "\n".join(lines[max(0, n.lineno - 8):n.lineno]))
                if not self.GUARD.search(seg) and (path.name, fn.name if fn else "<module>") not in self.REVIEWED:
                    problems.append(f"{path.name}:{n.lineno} {fn.name if fn else '<module>'} {hit}")
        self.assertEqual(problems, [], "Windows-only calls with no platform check before them")

    def test_no_shared_module_hardcodes_the_owners_name_in_what_a_mac_says(self):
        # the few places that still name the owner are Windows-only or are rewritten for the person on a Mac
        src = (ROOT / "memory.py").read_text(encoding="utf-8-sig")
        self.assertIn('replace("Omri", user_name())', src)
        src = (ROOT / "gil_brain.py").read_text(encoding="utf-8-sig")
        self.assertIn("if _gil_is_mac:", src)


if __name__ == "__main__":
    unittest.main()
