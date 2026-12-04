"""
What G.I.L. does to a Mac's desktop, how it speaks and listens for shortcuts, the face recogniser that runs without
InsightFace, and the Mac branches of the shared modules (actions, pc_control, updater, notify, gilplat…). macOS is faked:
no command is ever run, no window is ever touched.
"""
import sys, os, io, json, shutil, tempfile, threading, time, unittest, zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np

from mac import desktop, faceonnx, hotkeys, paths, permissions, proc, system, voice_out
from tests.macfakes import Sys

GRANTED, DENIED = permissions.GRANTED, permissions.DENIED


class NamedApp:
    def __init__(self, name, pid=1, policy=0):
        self._n, self._pid, self._pol = name, pid, policy

    def localizedName(self): return self._n
    def activationPolicy(self): return self._pol
    def processIdentifier(self): return self._pid


def appkit(apps=(), front=None, visible=(0, 0, 1440, 875), full=(0, 0, 1440, 900)):
    """A fake AppKit that knows the running apps, the one in front and the screen's usable area."""
    ws = SimpleNamespace(runningApplications=lambda: list(apps), frontmostApplication=lambda: front)
    rect = lambda r: SimpleNamespace(origin=SimpleNamespace(x=r[0], y=r[1]), size=SimpleNamespace(width=r[2], height=r[3]))
    scr = SimpleNamespace(frame=lambda: rect(full), visibleFrame=lambda: rect(visible))
    return SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: ws),
                           NSScreen=SimpleNamespace(mainScreen=lambda: scr))


def quartz(windows=(), screen=True):
    return SimpleNamespace(CGWindowListCopyWindowInfo=lambda opts, wid: list(windows),
                           kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
                           CGPreflightScreenCaptureAccess=lambda: screen)


# ── AppleScript text, clipboard, links ────────────────────────────────────────

class TestText(unittest.TestCase):
    def test_nothing_typed_by_the_person_can_break_out_of_an_applescript_string(self):
        q = desktop.applescript_quote('x" & (do shell script "rm -rf ~") & "')
        self.assertTrue(q.startswith('"') and q.endswith('"'))
        inner = q[1:-1]
        self.assertNotIn('"', inner.replace('\\"', ""))                # every quote is escaped
        self.assertEqual(desktop.applescript_quote("a\\b"), '"a\\\\b"')
        self.assertEqual(desktop.applescript_quote("two\nlines\r"), '"two lines "')
        self.assertEqual(len(desktop.applescript_quote("x" * 9000)), 4002)


class TestClipboardAndLinks(unittest.TestCase):
    def test_the_clipboard(self):
        with Sys(run={"pbpaste": (0, "hello", "")}) as s:
            self.assertEqual(desktop.clipboard_get(), "hello")
            self.assertTrue(desktop.clipboard_set("x"))
            self.assertTrue(desktop.clipboard_clear())
        self.assertEqual(len(s.ran("pbcopy")), 2)
        with Sys(run={"pbpaste": (1, "", "x")}):
            self.assertEqual(desktop.clipboard_get(), "")

    def test_only_web_links_are_opened(self):
        with Sys() as s:
            self.assertTrue(desktop.open_url("https://example.com/a?b=1"))
            for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://a b", "ftp://x", "", "x.com", 'https://x"y'):
                self.assertFalse(desktop.open_url(bad), bad)
        self.assertEqual(s.ran("open"), [["/usr/bin/open", "https://example.com/a?b=1"]])

    def test_the_app_index_finds_apps_one_level_down_and_ignores_the_rest(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "Safari.app").mkdir()
            (tmp / "Utilities" / "Terminal.app").mkdir(parents=True)
            (tmp / ".hidden" / "Secret.app").mkdir(parents=True)
            (tmp / "Deep" / "a" / "b" / "TooDeep.app").mkdir(parents=True)
            (tmp / "notes.txt").write_text("x")
            idx = desktop.app_index([(str(tmp), 2), (str(tmp / "missing"), 2)])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(sorted(idx), ["safari", "terminal"])
        self.assertTrue(idx["safari"].endswith("Safari.app"))


class TestApps(unittest.TestCase):
    def test_running_apps_are_the_ones_with_a_dock_icon_sorted_without_duplicates(self):
        apps = [NamedApp("Zoom"), NamedApp("Safari"), NamedApp("Dock", policy=1), NamedApp("Safari"), NamedApp("")]
        with Sys(appkit=appkit(apps)):
            self.assertEqual(desktop.running_apps(), ["Safari", "Zoom"])
            self.assertEqual(desktop.running_apps(1), ["Safari"])
        with Sys():
            self.assertEqual(desktop.running_apps(), [])

    def test_the_front_app_name_and_pid(self):
        front = NamedApp("Notes", pid=77)
        with Sys(appkit=appkit([front], front)):
            self.assertEqual((desktop.foreground_app(), desktop.foreground_pid()), ("Notes", 77))
        with Sys(appkit=appkit([], None)):
            self.assertEqual((desktop.foreground_app(), desktop.foreground_pid()), ("", 0))
        with Sys():
            self.assertEqual((desktop.foreground_app(), desktop.foreground_pid()), ("", 0))

    def test_a_window_title_is_read_only_when_the_person_already_allowed_screen_recording(self):
        front = NamedApp("Safari", pid=5)
        wins = [{"kCGWindowOwnerPID": 9, "kCGWindowLayer": 0, "kCGWindowName": "Other"},
                {"kCGWindowOwnerPID": 5, "kCGWindowLayer": 25, "kCGWindowName": "Menu"},
                {"kCGWindowOwnerPID": 5, "kCGWindowLayer": 0, "kCGWindowName": "  Cats — Wikipedia  "}]
        with Sys(appkit=appkit([front], front), quartz=quartz(wins, screen=True)):
            self.assertEqual(desktop.foreground_title(), "Cats — Wikipedia")
            self.assertEqual(desktop.window_titles(), ["Other", "Menu", "Cats — Wikipedia"])
            self.assertTrue(desktop.any_window_title_has(["wikipedia"]))
            self.assertFalse(desktop.any_window_title_has(["zoom meeting"]))
        with Sys(appkit=appkit([front], front), quartz=quartz(wins, screen=False)):
            self.assertEqual(desktop.foreground_title(), "")            # never asks by surprise
            self.assertEqual(desktop.window_titles(), [])
        with Sys():
            self.assertEqual(desktop.foreground_title(), "")

    def test_focus_and_quit(self):
        with Sys(appkit=appkit([NamedApp("Safari")])) as s:
            self.assertEqual(desktop.focus_app("Safari"), (True, "Focused: Safari"))
            self.assertFalse(desktop.focus_app("-a evil")[0])
            self.assertFalse(desktop.focus_app("")[0])
            self.assertEqual(desktop.quit_app("safari"), (True, "Closed: safari"))
            self.assertEqual(desktop.quit_app("Ghost"), (False, "Process not found: Ghost"))
            self.assertFalse(desktop.quit_app("--bad")[0])
        self.assertEqual(s.ran("open")[0], ["/usr/bin/open", "-a", "Safari"])
        script = s.ran("osascript")[0][-1]
        self.assertIn('tell application "safari" to quit', script)
        with Sys(run={"open": (1, "", "no")}):
            self.assertFalse(desktop.focus_app("Nope")[0])

    def test_quit_app_quotes_names_that_try_to_inject(self):
        evil = 'X" to quit\ndo shell script "x'
        with Sys(appkit=appkit([NamedApp(evil)])) as s:
            desktop.quit_app(evil)
        script = s.ran("osascript")[0][-1]
        self.assertNotIn("\n", script)
        self.assertEqual(script.count('"') - script.count('\\"'), 2)     # one quoted string: nothing escaped out of it


class TestWindows(unittest.TestCase):
    def setUp(self):
        self._p = [patch.object(permissions, "host_name", lambda: "G.I.L.")]
        for p in self._p:
            p.start()

    def tearDown(self):
        for p in self._p:
            p.stop()

    def test_moving_windows_needs_accessibility_and_says_so(self):
        with patch.object(permissions, "accessibility_status", lambda: DENIED), Sys() as s:
            for ok, msg in (desktop.maximize_window("Safari"), desktop.arrange_windows("Safari", "Notes")):
                self.assertFalse(ok)
                self.assertIn("Accessibility", msg)
        self.assertEqual(s.calls, [])

    def test_maximise_fills_the_usable_screen_below_the_menu_bar(self):
        with patch.object(permissions, "accessibility_status", lambda: GRANTED), \
                Sys(appkit=appkit([NamedApp("Safari")], visible=(0, 0, 1440, 875), full=(0, 0, 1440, 900))) as s:
            self.assertEqual(desktop.maximize_window("Safari"), (True, "Maximized: Safari"))
            self.assertFalse(desktop.maximize_window("Ghost")[0])
        script = [c for c in s.ran("osascript") if "System Events" in c[-1]][0][-1]
        self.assertIn("set position to {0, 25}", script)               # 900 - 875 = the menu bar's height
        self.assertIn("set size to {1440, 875}", script)

    def test_two_apps_share_the_screen(self):
        with patch.object(permissions, "accessibility_status", lambda: GRANTED), \
                Sys(appkit=appkit([], visible=(0, 0, 1000, 800), full=(0, 0, 1000, 825))) as s:
            ok, msg = desktop.arrange_windows("Safari", "Notes")
        self.assertTrue(ok)
        self.assertIn("Safari | Notes", msg)
        scripts = [c[-1] for c in s.ran("osascript")]
        self.assertTrue(any("{0, 25}" in t and "{500, 800}" in t for t in scripts))      # left half
        self.assertTrue(any("{500, 25}" in t for t in scripts))                          # right half
        with patch.object(permissions, "accessibility_status", lambda: GRANTED), \
                Sys(appkit=appkit(), run={"osascript": (1, "", "x")}):
            self.assertFalse(desktop.arrange_windows("A")[0])

    def test_a_terminal_opens_in_the_right_folder_with_the_command_quoted(self):
        with Sys() as s:
            self.assertTrue(desktop.open_terminal('echo "hi"', cwd="/Users/me/My Projects"))
            self.assertTrue(desktop.open_terminal())
        script = s.ran("osascript")[0][-1]
        self.assertIn("cd '/Users/me/My Projects' && echo \\\"hi\\\"", script)
        self.assertIn('do script ""', s.ran("osascript")[1][-1])


class TestKeysAndPower(unittest.TestCase):
    def setUp(self):
        self._p = [patch.object(permissions, "host_name", lambda: "G.I.L.")]
        for p in self._p:
            p.start()

    def tearDown(self):
        desktop.cancel_power()
        for p in self._p:
            p.stop()

    def test_hotkeys(self):
        with patch.object(permissions, "accessibility_status", lambda: GRANTED), \
                patch.object(system, "post_key", return_value=True) as pk:
            self.assertEqual(desktop.hotkey("cmd", "v"), (True, "ok"))
            pk.assert_called_with(9, system.FLAG_CMD)
            desktop.hotkey("ctrl", "shift", "left")
            pk.assert_called_with(123, system.FLAG_CTRL | system.FLAG_SHIFT)
            self.assertFalse(desktop.hotkey("cmd", "banana")[0])
            self.assertFalse(desktop.hotkey("cmd")[0])
        with patch.object(permissions, "accessibility_status", lambda: DENIED), patch.object(system, "post_key") as pk:
            self.assertIn("Accessibility", desktop.hotkey("cmd", "v")[1])
        pk.assert_not_called()

    def test_a_secret_goes_through_the_clipboard_and_the_clipboard_is_wiped_after(self):
        timers = []
        with patch.object(desktop, "clipboard_set", return_value=True) as cs, \
                patch.object(desktop, "hotkey", return_value=(True, "ok")) as hk, \
                patch.object(desktop.threading, "Timer", lambda t, fn: timers.append((t, fn)) or MagicMock()):
            self.assertEqual(desktop.paste_secret("s3cret"), (True, "ok"))
        cs.assert_called_once_with("s3cret")
        hk.assert_called_once_with("cmd", "v")
        self.assertEqual(len(timers), 1)
        self.assertIs(timers[0][1], desktop.clipboard_clear)
        with patch.object(desktop, "clipboard_set", return_value=False):
            self.assertFalse(desktop.paste_secret("x")[0])

    def test_power(self):
        with patch.object(system, "lock_screen", return_value=(True, "x")), Sys() as s:
            self.assertEqual(desktop.power("sleep")[0], True)
            self.assertEqual(desktop.power("lock"), (True, "Screen locked."))
            self.assertTrue(desktop.power("restart")[0])
            self.assertTrue(desktop.power("shutdown")[0])
            self.assertFalse(desktop.power("explode")[0])
        self.assertEqual(s.ran("pmset")[0][1], "sleepnow")
        scripts = [c[-1] for c in s.ran("osascript")]
        self.assertEqual(scripts, ['tell application "System Events" to restart', 'tell application "System Events" to shut down'])
        with Sys(run={"osascript": (1, "", "x")}):
            ok, msg = desktop.power("restart")
        self.assertFalse(ok)
        self.assertIn("wouldn't", msg)

    def test_restart_waits_so_that_cancel_still_works(self):
        with patch.object(desktop, "power") as pw:
            msg = desktop.schedule_power("restart", 30)
            self.assertIn("30", msg)
            self.assertTrue(desktop.cancel_power())
            self.assertFalse(desktop.cancel_power())
            desktop.schedule_power("shutdown", 0.05)
            self.assertTrue(self.wait(lambda: pw.called))
        pw.assert_called_once_with("shutdown")

    @staticmethod
    def wait(cond, seconds=2.0):
        end = time.time() + seconds
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.01)
        return False


class TestMusicAndPictures(unittest.TestCase):
    def test_now_playing_asks_only_apps_that_are_open(self):
        with Sys(appkit=appkit([NamedApp("Spotify")]), run={"osascript": (0, "Song — Artist\n", "")}) as s:
            self.assertEqual(desktop.now_playing(), "Song — Artist")
        self.assertIn('tell application "Spotify"', s.ran("osascript")[0][-1])
        with Sys(appkit=appkit([NamedApp("Safari")])) as s:
            self.assertIsNone(desktop.now_playing())
        self.assertEqual(s.calls, [])
        with Sys(appkit=appkit([NamedApp("Music")]), run={"osascript": (0, "", "")}):
            self.assertIsNone(desktop.now_playing())                    # nothing playing

    def test_spotify_commands_are_a_short_list(self):
        with Sys(appkit=appkit([NamedApp("Spotify")])) as s:
            self.assertTrue(desktop.spotify_command("playpause"))
            self.assertFalse(desktop.spotify_command("quit; do shell script"))
        self.assertEqual(len(s.ran("osascript")), 1)
        with Sys(appkit=appkit([])) as s:
            self.assertFalse(desktop.spotify_command("next track"))

    def test_screen_pictures(self):
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "shot.png"

        def make(cmd):
            Path(cmd[-1]).write_bytes(b"png")
            return (0, "", "")
        try:
            with Sys(run={"screencapture": make}) as s:
                self.assertTrue(desktop.capture_screen(str(out), region=(1, 2, 3, 4), jpeg=True))
            cmd = s.ran("screencapture")[0]
            self.assertEqual(cmd[1:6], ["-x", "-t", "jpg", "-R", "1,2,3,4"])
            out.unlink()
            with Sys(run={"screencapture": (1, "", "denied")}):
                self.assertFalse(desktop.capture_screen(str(out)))
            front = NamedApp("Notes", pid=5)
            wins = [{"kCGWindowOwnerPID": 5, "kCGWindowLayer": 0, "kCGWindowNumber": 42}]
            with Sys(appkit=appkit([front], front), quartz=quartz(wins), run={"screencapture": make}) as s:
                self.assertTrue(desktop.capture_front_window(str(out)))
            self.assertIn("-l", s.ran("screencapture")[0])
            self.assertIn("42", s.ran("screencapture")[0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_finding_a_browser_window_we_opened(self):
        with Sys(run={"pgrep": (0, "123\n456\nx\n", "")}) as s:
            self.assertEqual(desktop.pids_with_argument("--user-data-dir=/x"), [123, 456])
        self.assertEqual(s.ran("pgrep")[0][-2:], ["--", "--user-data-dir=/x"])    # `--`: the fragment is never an option
        with Sys(run={"pgrep": (1, "", "")}):
            self.assertEqual(desktop.pids_with_argument("zzz"), [])


# ── speaking ──────────────────────────────────────────────────────────────────

class FakeProc:
    """A sound-making process that runs until it is told to stop."""
    made = []

    def __init__(self, cmd, **kw):
        self.cmd, self.running, self.terminated = cmd, True, False
        FakeProc.made.append(self)

    def poll(self): return None if self.running else 0
    def terminate(self): self.running, self.terminated = False, True
    def wait(self, t=None): return 0
    def kill(self): self.running = False


class TestVoiceOut(unittest.TestCase):
    def setUp(self):
        FakeProc.made = []
        self._p = patch.object(voice_out.subprocess, "Popen", FakeProc)
        self._p.start()

    def tearDown(self):
        self._p.stop()

    def test_a_file_plays_until_it_ends_or_stop_is_said(self):
        threading.Timer(0.2, lambda: setattr(FakeProc.made[0], "running", False)).start()
        self.assertTrue(voice_out.play_file("/tmp/a.mp3"))
        self.assertEqual(FakeProc.made[0].cmd, ["/usr/bin/afplay", "/tmp/a.mp3"])
        self.assertFalse(FakeProc.made[0].terminated)
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        self.assertTrue(voice_out.play_file("/tmp/b.mp3", stop.is_set))
        self.assertTrue(FakeProc.made[1].terminated)                       # "stop" cut it off
        n = len(FakeProc.made)
        self.assertTrue(voice_out.play_file("/tmp/c.mp3", lambda: True))
        self.assertEqual(len(FakeProc.made), n)                            # already told to stop: never even started

    def test_stop_cuts_off_what_is_playing_now(self):
        t = threading.Thread(target=voice_out.play_file, args=("/tmp/a.mp3",))
        t.start()
        deadline = time.time() + 2
        while not FakeProc.made and time.time() < deadline:
            time.sleep(0.01)
        voice_out.stop()
        t.join(3)
        self.assertTrue(FakeProc.made[0].terminated)
        voice_out.stop()                                                   # nothing playing: harmless

    def test_say_uses_the_hebrew_voice_for_hebrew_and_never_reads_text_as_an_option(self):
        for text, voice in (("hello", None), ("שלום עולם", "Carmit"), ("-v evil", None)):
            threading.Timer(0.1, lambda: setattr(FakeProc.made[-1], "running", False)).start()
            voice_out.say(text)
            cmd = FakeProc.made[-1].cmd
            self.assertEqual(cmd[0], "/usr/bin/say")
            self.assertEqual(cmd[-2:], ["--", text])
            self.assertEqual(("-v" in cmd and cmd[cmd.index("-v") + 1]) or None, voice)
        self.assertTrue(voice_out.say("   "))                               # nothing to say is fine
        self.assertEqual(len(FakeProc.made), 3)

    def test_a_missing_player_is_reported_not_raised(self):
        with patch.object(voice_out.subprocess, "Popen", side_effect=FileNotFoundError):
            self.assertFalse(voice_out.play_file("/tmp/a.mp3"))
            self.assertFalse(voice_out.say("x"))

    def test_voices(self):
        with Sys(run={"say": (0, "Carmit he_IL # שלום\nAlex en_US # Hello\n\n", "")}):
            self.assertEqual(voice_out.voices(), ["Carmit", "Alex"])
        with Sys(run={"say": (1, "", "")}):
            self.assertEqual(voice_out.voices(), [])


# ── shortcuts ─────────────────────────────────────────────────────────────────

class TestHotkeys(unittest.TestCase):
    def tearDown(self):
        hotkeys._instance = None

    def test_parse(self):
        self.assertEqual(hotkeys.parse("ctrl+shift+g"), (5, (1 << 18) | (1 << 17)))
        self.assertEqual(hotkeys.parse("Cmd + Option + K"), (40, (1 << 20) | (1 << 19)))
        for bad in ("g", "ctrl+shift", "ctrl+banana+g", "ctrl+shift+f13", ""):
            with self.assertRaises(ValueError):
                hotkeys.parse(bad)

    def test_a_shortcut_fires_only_for_its_own_keys_and_ignores_status_bits(self):
        hk, fired = hotkeys.Hotkeys(), []
        hk.add("ctrl+shift+g", lambda: fired.append("wake"))
        hk.add("ctrl+shift+c", lambda: 1 / 0)
        code, flags = hotkeys.parse("ctrl+shift+g")
        self.assertTrue(hk.handle(code, flags | 0x100))                    # a low "device" bit changes nothing
        self.assertFalse(hk.handle(code, 1 << 18))                         # ctrl alone
        self.assertFalse(hk.handle(0, flags))                              # shift+ctrl+a
        self.assertTrue(hk.handle(*hotkeys.parse("ctrl+shift+c")))         # a failing action is swallowed
        self.assertEqual(fired, ["wake"])

    def test_listening_needs_the_macs_appkit_and_stops_cleanly(self):
        removed = []
        ak = SimpleNamespace(NSEvent=SimpleNamespace(
            addGlobalMonitorForEventsMatchingMask_handler_=lambda mask, fn: ("monitor", mask),
            removeMonitor_=lambda m: removed.append(m)))
        hk = hotkeys.Hotkeys()
        with Sys():
            self.assertFalse(hk.start())
        with Sys(appkit=ak):
            self.assertTrue(hk.start())
            self.assertTrue(hk.start())                                    # twice is fine
            hk.stop()
        self.assertEqual(removed, [("monitor", hotkeys.NS_KEY_DOWN_MASK)])
        ak.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_ = MagicMock(side_effect=RuntimeError("no permission"))
        with Sys(appkit=ak):
            self.assertFalse(hotkeys.Hotkeys().start())

    def test_the_three_defaults_reach_the_engine(self):
        captured = {}
        engine = MagicMock()

        class HK(hotkeys.Hotkeys):
            def start(self):
                captured["hk"] = self
                return True
        with patch.object(hotkeys, "Hotkeys", HK):
            self.assertTrue(hotkeys.register_defaults(engine))
            self.assertTrue(hotkeys.register_defaults(engine))              # second call changes nothing
        hk = captured["hk"]
        hk.handle(*hotkeys.parse("ctrl+shift+g"))
        engine._manual_activate.assert_called_once()
        hk.handle(*hotkeys.parse("ctrl+shift+s"))
        engine._visual_inspect.assert_called_once()
        hk.handle(*hotkeys.parse("ctrl+shift+c"))
        engine.window.after.assert_called_once()


# ── face recognition without InsightFace ──────────────────────────────────────

def _zip_bytes(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, size in files.items():
            z.writestr(name, b"\0" * size)
    return buf.getvalue()


class TestFaceModels(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.good = _zip_bytes({"buffalo_s/det_500m.onnx": 1_200_000, "buffalo_s/w600k_mbf.onnx": 5_500_000,
                                "buffalo_s/1k3d68.onnx": 100, "buffalo_s/genderage.onnx": 100})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def opener(self, blob):
        return lambda url: (iter([blob[i:i + 300_000] for i in range(0, len(blob), 300_000)]), len(blob))

    def test_only_the_two_needed_files_are_kept_and_progress_is_reported(self):
        seen = []
        folder = self.tmp / "m"
        ok, msg = faceonnx.download_models(lambda d, t: seen.append((d, t)), folder, "https://x/y.zip", self.opener(self.good))
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["det_500m.onnx", "w600k_mbf.onnx"])
        self.assertTrue(faceonnx.have_models(folder))
        self.assertEqual(seen[-1][0], seen[-1][1])
        self.assertTrue(all(b >= a for (a, _), (b, _) in zip(seen, seen[1:])))
        calls = []
        ok2, msg2 = faceonnx.download_models(folder=folder, opener=lambda u: calls.append(u))
        self.assertTrue(ok2)
        self.assertEqual(calls, [])                                         # already there: nothing downloaded

    def test_a_zip_without_the_files_or_with_damaged_ones_is_explained(self):
        folder = self.tmp / "m"
        bad = _zip_bytes({"buffalo_s/other.onnx": 10})
        ok, msg = faceonnx.download_models(folder=folder, opener=self.opener(bad))
        self.assertFalse(ok)
        self.assertIn("didn't contain", msg)
        small = _zip_bytes({"det_500m.onnx": 10, "w600k_mbf.onnx": 10})
        ok, msg = faceonnx.download_models(folder=folder, opener=self.opener(small))
        self.assertFalse(ok)
        self.assertIn("damaged", msg)
        self.assertFalse(faceonnx.have_models(folder))

    def test_no_internet_and_junk_are_explained(self):
        for opener in (MagicMock(side_effect=OSError("down")), self.opener(b"this is not a zip")):
            ok, msg = faceonnx.download_models(folder=self.tmp / "m", opener=opener)
            self.assertFalse(ok)
            self.assertIn("couldn't download", msg)
        self.assertEqual([p for p in (self.tmp / "m").glob("*.zip")], [])    # no half-files left behind

    def test_have_models_needs_both_files_at_full_size(self):
        self.assertFalse(faceonnx.have_models(self.tmp / "nothing"))
        (self.tmp / "det_500m.onnx").write_bytes(b"\0" * 1_200_000)
        self.assertFalse(faceonnx.have_models(self.tmp))
        (self.tmp / "w600k_mbf.onnx").write_bytes(b"\0" * 100)
        self.assertFalse(faceonnx.have_models(self.tmp))
        (self.tmp / "w600k_mbf.onnx").write_bytes(b"\0" * 5_500_000)
        self.assertTrue(faceonnx.have_models(self.tmp))

    def test_the_models_live_in_the_data_folder(self):
        with patch.dict(os.environ, {"GIL_DATA_DIR": str(self.tmp)}):
            self.assertEqual(faceonnx.models_dir(), self.tmp / "models" / "buffalo_s")


class TestFaceGeometry(unittest.TestCase):
    def test_the_alignment_matrix_recovers_a_known_turn_and_scale(self):
        src = np.array([[10, 20], [60, 25], [35, 50], [15, 80], [55, 85]], np.float32)
        theta, scale, shift = np.deg2rad(20), 1.7, np.array([5.0, -3.0])
        rot = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
        dst = scale * src @ rot.T + shift
        m = faceonnx.similarity_transform(src, dst)
        self.assertEqual(m.shape, (2, 3))
        mapped = src @ m[:, :2].T + m[:, 2]
        np.testing.assert_allclose(mapped, dst, atol=1e-3)

    def test_the_identity_stays_the_identity(self):
        pts = np.array([[0, 0], [10, 0], [0, 10], [10, 10]], np.float32)
        np.testing.assert_allclose(faceonnx.similarity_transform(pts, pts), [[1, 0, 0], [0, 1, 0]], atol=1e-5)

    def test_a_mirror_image_is_not_turned_into_a_rotation(self):
        pts = np.array([[1, 0], [5, 1], [2, 7], [8, 9]], np.float32)
        m = faceonnx.similarity_transform(pts, pts * [-1, 1])
        self.assertGreater(np.linalg.det(m[:, :2]), 0)                      # only shift, turn and one scale: never a flip

    def test_align_face_gives_a_112_square(self):
        img = np.random.randint(0, 255, (240, 320, 3), np.uint8)
        lm = np.array([[120, 100], [200, 100], [160, 140], [130, 180], [190, 180]], np.float32)
        out = faceonnx.align_face(img, lm)
        self.assertEqual(out.shape, (112, 112, 3))
        self.assertEqual(faceonnx.align_face(img, lm, size=224).shape, (224, 224, 3))

    def test_overlapping_boxes_are_merged(self):
        dets = np.array([[10, 10, 50, 50, 0.9], [12, 12, 52, 52, 0.8], [200, 200, 240, 240, 0.7]], np.float32)
        self.assertEqual(sorted(faceonnx._nms(dets, 0.4)), [0, 2])

    def test_a_face_exposes_what_g_i_l_reads_from_it(self):
        f = faceonnx.Face([1, 2, 3, 4], np.zeros((5, 2)), 0.9)
        self.assertIsNone(f.normed_embedding)
        f.embedding = np.array([3.0, 4.0])
        np.testing.assert_allclose(f.normed_embedding, [0.6, 0.8])

    def test_a_wrong_detector_file_is_refused_with_a_clear_message(self):
        sess = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(name="in")], get_outputs=lambda: [SimpleNamespace(name=str(i)) for i in range(4)])
        with self.assertRaises(ValueError):
            faceonnx.Detector(sess)


# ── the shared modules, as they behave on a Mac ───────────────────────────────

class TestSharedOnAMac(unittest.TestCase):
    def test_gilplat_data_log_and_database_folders(self):
        import gilplat
        tmp = Path(tempfile.mkdtemp())
        try:
            with patch.dict(os.environ, {"GIL_DATA_DIR": str(tmp), "GIL_LOG_DIR": ""}):
                self.assertEqual(gilplat.data_dir(), tmp)
                self.assertEqual(gilplat.log_dir(), tmp)
                self.assertEqual(gilplat.db_dir(), tmp / "database")
            with patch.dict(os.environ, {"GIL_DATA_DIR": "", "GIL_LOG_DIR": str(tmp / "logs")}):
                self.assertEqual(gilplat.data_dir(), gilplat.ROOT / "data")
                self.assertEqual(gilplat.db_dir(), gilplat.ROOT / "database")        # Windows: exactly where it always was
                self.assertEqual(gilplat.log_dir(), tmp / "logs")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_mac_never_says_the_owners_name_and_windows_always_does(self):
        import gilplat
        tmp = Path(tempfile.mkdtemp())
        try:
            with patch.dict(os.environ, {"GIL_DATA_DIR": str(tmp), "GIL_USER": ""}):
                with patch.object(gilplat, "IS_MAC", False):
                    self.assertEqual(gilplat.user_name(), "Omri")
                with patch.object(gilplat, "IS_MAC", True):
                    self.assertEqual(gilplat.user_name(), "there")
                    (tmp / "user_profile.json").write_text(json.dumps({"name": "Dad", "address_as": "Abba"}), encoding="utf-8")
                    self.assertEqual(gilplat.user_name(), "Abba")
                    (tmp / "user_profile.json").write_text("{nope", encoding="utf-8")
                    self.assertEqual(gilplat.user_name(), "there")
                    os.environ["GIL_USER"] = "Dad"
                    self.assertEqual(gilplat.user_name(), "Dad")
                with patch.object(gilplat, "IS_MAC", False):
                    self.assertEqual(gilplat.user_name(), "Omri")                    # signing in elsewhere changes nothing on Windows
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_updater_asks_for_the_zip_that_fits_the_chip(self):
        import updater
        with patch.object(updater, "IS_MAC", True):
            with patch("platform.machine", lambda: "arm64"):
                self.assertEqual(updater._asset_name(), "GIL-mac-arm64.zip")
            with patch("platform.machine", lambda: "x86_64"):
                self.assertEqual(updater._asset_name(), "GIL-mac-x86_64.zip")
        with patch.object(updater, "IS_MAC", False):
            self.assertEqual(updater._asset_name(), updater.ASSET_NAME)

    def test_a_mac_finds_its_own_download_on_the_release_page(self):
        import updater
        release = {"tag_name": "v99.0.0", "body": "notes", "assets": [
            {"name": "GIL.zip", "browser_download_url": "https://x/win.zip", "size": 1},
            {"name": "GIL-mac-arm64.zip", "browser_download_url": "https://x/arm.zip", "size": 2},
            {"name": "GIL-mac-x86_64.zip", "browser_download_url": "https://x/intel.zip", "size": 3}]}
        resp = SimpleNamespace(status_code=200, json=lambda: release, raise_for_status=lambda: None)
        with patch.object(updater, "IS_MAC", True), patch("platform.machine", lambda: "x86_64"), \
                patch.object(updater.requests, "get", lambda *a, **k: resp):
            info = updater.fetch_latest_release()
        self.assertEqual(info["download_url"], "https://x/intel.zip")

    def test_a_mac_update_goes_to_downloads_and_never_into_the_running_bundle(self):
        import updater
        tmp = Path(tempfile.mkdtemp())
        chunks = SimpleNamespace(headers={"content-length": "6"}, raise_for_status=lambda: None,
                                 iter_content=lambda chunk_size: iter([b"abc", b"def"]))
        progress = []
        try:
            with patch.object(updater, "IS_MAC", True), patch.object(Path, "home", lambda: tmp), \
                    patch.object(updater.requests, "get", lambda *a, **k: chunks), Sys() as s:
                (tmp / "Downloads").mkdir()
                ok, msg = updater.download_and_install("https://x/GIL-mac-arm64.zip?token=1", progress.append)
            self.assertTrue(ok, msg)
            self.assertEqual((tmp / "Downloads" / "GIL-mac-arm64.zip").read_bytes(), b"abcdef")
            self.assertEqual(progress[-1], 1.0)
            self.assertIn("Downloads", msg)
            self.assertEqual(s.ran("open")[0][1], "-R")                                   # shown in Finder
            with patch.object(updater, "IS_MAC", True), patch.object(updater.requests, "get", side_effect=OSError("down")):
                ok, msg = updater.download_and_install("https://x/a.zip")
            self.assertFalse(ok)
            self.assertIn("Download failed", msg)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_pc_control_on_a_mac_uses_the_mac_and_never_windows_calls(self):
        import pc_control
        with patch.object(pc_control, "IS_MAC", True), patch.object(system, "lock_screen", return_value=(True, "x")), \
                patch.object(system, "get_volume", return_value=(40, False)), \
                patch.object(system, "set_volume", return_value=(True, "ok")) as setv, \
                patch.object(system, "toggle_mute", return_value=(True, "ok")) as tog, Sys() as s:
            self.assertEqual(pc_control.pc_lock(), "Screen locked.")
            self.assertIn("sleep", pc_control.pc_sleep().lower())
            self.assertEqual(pc_control.get_system_volume(), 40)
            self.assertEqual(pc_control.set_system_volume(250), "Mac volume set to 100%.")
            setv.assert_called_with(100)
            self.assertEqual(pc_control.mute_system(), "Mac muted.")
            tog.assert_called_once()
            self.assertEqual(pc_control.cancel_shutdown(), "Nothing was scheduled.")
            self.assertIn("Restarting in", pc_control.pc_restart())
            self.assertEqual(pc_control.cancel_shutdown(), "Shutdown cancelled.")
        self.assertEqual(s.ran("shutdown"), [])

    def test_mute_does_nothing_when_already_muted(self):
        import pc_control
        with patch.object(pc_control, "IS_MAC", True), patch.object(system, "get_volume", return_value=(40, True)), \
                patch.object(system, "toggle_mute") as tog:
            self.assertEqual(pc_control.mute_system(), "Mac muted.")
        tog.assert_not_called()

    def test_notifications_use_the_notification_centre_on_a_mac(self):
        import notify
        with patch.object(notify.sys, "platform", "darwin"), patch.object(system, "notify", return_value=True) as n:
            self.assertTrue(notify.toast("Title", "Body"))
        n.assert_called_once()
        self.assertEqual(n.call_args[0], ("Title", "Body"))

    def test_actions_on_a_mac_open_things_through_the_mac(self):
        import actions
        with patch.object(actions, "IS_MAC", True), patch.object(desktop, "open_url", return_value=True), \
                patch.object(desktop, "app_index", return_value={"safari": "/Applications/Safari.app"}), \
                patch.object(desktop, "open_app_path", return_value=True) as oap, \
                patch.object(desktop, "focus_app", return_value=(True, "Focused: X")), \
                patch.object(desktop, "maximize_window", return_value=(True, "Maximized: X")), \
                patch.object(desktop, "quit_app", return_value=(True, "Closed: X")), \
                patch.object(desktop, "now_playing", return_value="Song — A"), \
                patch.object(desktop, "open_terminal", return_value=True) as term, \
                patch.object(desktop, "open_path", return_value=True):
            self.assertEqual(actions.open_url("https://example.com"), "Opened https://example.com")
            actions._INDEX_BUILT = False
            actions._build_app_index()
            self.assertIn("safari", actions._APP_INDEX)
            self.assertEqual(actions.open_app("safari"), "Launched safari.")
            oap.assert_called_with("/Applications/Safari.app")
            self.assertEqual(actions.focus_window("X"), "Focused: X")
            self.assertEqual(actions.maximize_window("X"), "Maximized: X")
            self.assertEqual(actions.close_window("X"), "Closed: X")
            self.assertEqual(actions.get_spotify_now_playing(), "Song — A")
            self.assertTrue(actions.open_terminal("ls"))
            term.assert_called_with("ls")
            self.assertTrue(actions.open_file("/tmp").startswith("Opened"))

    def test_a_mac_never_launches_a_store_app(self):
        import actions
        with patch.object(actions, "IS_MAC", True):
            self.assertFalse(actions._launch_store_app("Calculator"))

    def test_apps_with_dashes_or_shell_characters_are_refused_on_a_mac(self):
        import actions
        with patch.object(actions, "IS_MAC", True), patch.object(actions, "_stubborn_speak"), \
                patch.object(desktop, "open_app_path", return_value=False), Sys() as s:
            for bad in ("x; rm -rf ~", "-a evil", "a && b", "$(whoami)"):
                self.assertTrue(actions.open_app(bad).startswith("Could not find"), bad)
        self.assertEqual(s.ran("open"), [])

    def test_context_engine_knows_mac_app_names(self):
        import context_engine as ce
        self.assertEqual(ce.mac_proc_key("Google Chrome"), ce.mac_proc_key("google chrome"))
        self.assertTrue(ce.mac_proc_key("Visual Studio Code"))
        self.assertEqual(ce.mac_proc_key("Some Unknown App"), "some unknown app")

    def test_other_files_that_g_i_l_writes_follow_the_data_folder(self):
        import ast
        root = Path(__file__).resolve().parent.parent
        stale = []
        for py in root.glob("*.py"):
            if py.name.startswith("_") or py.name in ("gilplat.py", "viewer3d.py", "gui.py"):    # gui.py is the Windows Tk window
                continue
            tree = ast.parse(py.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                # Path(__file__).parent / "data": a place a Mac app bundle can't be written to
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) \
                        and node.right.value == "data" and "__file__" in ast.dump(node.left):
                    stale.append(f"{py.name}:{node.lineno}")
        self.assertEqual(stale, [], "these still write next to the code instead of through gilplat.data_dir()")


if __name__ == "__main__":
    unittest.main()
