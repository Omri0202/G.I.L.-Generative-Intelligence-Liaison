"""
Tests for the Mac low-level pieces: paths, system info, permissions, the actions a gesture can do,
the pointer and link opening. macOS itself is faked (tests/macfakes.py), so these run anywhere.
"""
import sys, os, json, plistlib, shutil, tempfile, types, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gesture_catalog as cat
import gilplat
from mac import links, native, paths, permissions, pointer, proc, sysinfo, system
from tests.macfakes import FakeAV, FakeApp, FakeAppKit, FakeAppServices, FakeQuartz, Sys


class TestPlatformFlags(unittest.TestCase):

    def test_data_dir_defaults_next_to_the_code_and_follows_the_environment(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIL_DATA_DIR", None)
            self.assertEqual(gilplat.data_dir(), gilplat.ROOT / "data")
        with patch.dict(os.environ, {"GIL_DATA_DIR": "/tmp/x"}):
            self.assertEqual(gilplat.data_dir(), Path("/tmp/x"))

    def test_log_dir_falls_back_to_the_data_dir(self):
        with patch.dict(os.environ, {"GIL_DATA_DIR": "/d"}, clear=False):
            os.environ.pop("GIL_LOG_DIR", None)
            self.assertEqual(gilplat.log_dir(), Path("/d"))
        with patch.dict(os.environ, {"GIL_LOG_DIR": "/l"}):
            self.assertEqual(gilplat.log_dir(), Path("/l"))


class TestCatalogPerPlatform(unittest.TestCase):

    def test_windows_keeps_every_quick_action(self):
        ids = {q["id"] for q in cat.quick_for(False)}
        self.assertTrue({"dnd_toggle", "open_chat", "announce", "volume_up"} <= ids)

    def test_mac_drops_what_has_no_equivalent(self):
        ids = {q["id"] for q in cat.quick_for(True)}
        self.assertFalse(ids & cat.MAC_UNAVAILABLE)
        self.assertTrue({"volume_up", "play_pause", "screenshot", "show_desktop", "lock_screen", "gestures_off"} <= ids)

    def test_default_bindings_on_a_mac_never_use_a_dropped_action(self):
        ids = {q["id"] for q in cat.quick_for(True)}
        for gid, b in cat.default_bindings_for(True).items():
            self.assertIn(b["action"], ids, gid)
        self.assertEqual(cat.default_bindings_for(False)["rock_on"]["action"], "dnd_toggle")   # Windows unchanged

    def test_mac_apps_are_names_open_a_understands(self):
        self.assertIn("Finder", {a["target"] for a in cat._APPS_MAC})
        self.assertIn("File Explorer", {a["name"] for a in cat._APPS_WIN})

    def test_posix_app_path_is_an_app(self):
        r = cat.parse_target("/Applications/Spotify.app")
        self.assertEqual((r["type"], r["label"]), ("open_app", "Spotify"))
        self.assertEqual(cat.parse_target("~/Applications/Foo.app")["type"], "open_app")


class TestPaths(unittest.TestCase):

    def test_folders_are_the_mac_ones(self):
        with patch("os.path.expanduser", lambda p: "/Users/dad" if p == "~" else p):
            self.assertEqual(paths.support_dir(), Path("/Users/dad/Library/Application Support/GIL"))
            self.assertEqual(paths.logs_dir(), Path("/Users/dad/Library/Logs/GIL"))

    def test_setup_environment_points_gil_at_them_and_creates_them(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with patch.dict(os.environ, {}, clear=False), patch.object(paths, "home", lambda: tmp):
                os.environ.pop("GIL_DATA_DIR", None); os.environ.pop("GIL_LOG_DIR", None)
                env = paths.setup_environment()
                self.assertTrue(Path(env["data"]).is_dir() and Path(env["logs"]).is_dir())
                self.assertTrue(env["data"].startswith(str(tmp)))
                for k in ("GIL_DATA_DIR", "GIL_LOG_DIR"):
                    os.environ.pop(k, None)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_an_environment_already_set_is_respected(self):
        with patch.dict(os.environ, {"GIL_DATA_DIR": "/elsewhere", "GIL_LOG_DIR": "/logs"}):
            self.assertEqual(paths.setup_environment()["data"], "/elsewhere")

    def test_model_is_found_where_the_app_keeps_it_and_ignored_when_tiny(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "data").mkdir()
            model = tmp / "data" / paths.MODEL_NAME
            model.write_bytes(b"x" * 10)
            with patch.object(paths, "resources_dir", lambda: tmp), patch.dict(os.environ, {"GIL_DATA_DIR": str(tmp / "nope")}):
                os.environ.pop("GIL_MODEL_FILE", None)
                self.assertIsNone(paths.find_model())                    # too small to be the model
                model.write_bytes(b"x" * 1_100_000)
                self.assertEqual(paths.find_model(), model)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_frozen_app_knows_its_bundle(self):
        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", "/Applications/GIL.app/Contents/MacOS/GIL"):
            self.assertEqual(paths.bundle_path().name, "GIL.app")


class TestSysinfo(unittest.TestCase):

    def test_versions_and_names(self):
        self.assertEqual(sysinfo.major("14.5"), 14)
        self.assertEqual(sysinfo.major("10.16"), 11)         # how an old Python reports Big Sur
        self.assertEqual(sysinfo.major("10.15.7"), 10)
        self.assertEqual(sysinfo.major("26.0"), 26)
        self.assertEqual(sysinfo.major(""), 0)
        self.assertEqual(sysinfo.macos_name("15.1"), "Sequoia")
        self.assertEqual(sysinfo.macos_name("12.7"), "Monterey")

    def test_settings_wording_changed_in_ventura(self):
        self.assertTrue(sysinfo.uses_system_settings("13.0"))
        self.assertFalse(sysinfo.uses_system_settings("12.6"))

    def test_chip_model_and_rosetta_come_from_sysctl(self):
        script = {"sysctl": lambda cmd: {
            "machdep.cpu.brand_string": (0, "Apple M2\n", ""), "hw.model": (0, "Mac14,2\n", ""),
            "sysctl.proc_translated": (0, "1\n", ""), "hw.memsize": (0, str(8 * 1024 ** 3) + "\n", "")}[cmd[-1]]}
        with Sys(run=script):
            self.assertEqual(sysinfo.chip(), "Apple M2")
            self.assertEqual(sysinfo.model(), "Mac14,2")
            self.assertTrue(sysinfo.translated())
            self.assertEqual(sysinfo.memory_gb(), 8)
            self.assertIn("Rosetta", sysinfo.app_arch_matches_mac())

    def test_a_failing_sysctl_gives_empty_not_an_error(self):
        with Sys(run={"sysctl": (1, "", "boom")}):
            self.assertEqual((sysinfo.chip(), sysinfo.model(), sysinfo.memory_gb()), ("", "", 0))
            self.assertFalse(sysinfo.translated())

    def test_snapshot_has_everything_the_report_prints(self):
        with Sys(run={"sysctl": (0, "x\n", "")}):
            snap = sysinfo.snapshot()
        for k in ("macos", "arch", "chip", "model", "python", "libs", "rosetta", "frozen"):
            self.assertIn(k, snap)


class TestPermissions(unittest.TestCase):

    def test_camera_status_words(self):
        for code, word in ((0, "not_asked"), (1, "restricted"), (2, "denied"), (3, "granted")):
            with Sys(av=FakeAV(video=code)):
                self.assertEqual(permissions.camera_status(), word)

    def test_unknown_when_the_framework_is_missing(self):
        with Sys():
            self.assertEqual(permissions.camera_status(), "unknown")
            self.assertEqual(permissions.microphone_status(), "unknown")

    def test_accessibility_from_the_framework(self):
        with Sys(appsvc=FakeAppServices(trusted=True)):
            self.assertEqual(permissions.accessibility_status(), "granted")
        with Sys(appsvc=FakeAppServices(trusted=False)):
            self.assertEqual(permissions.accessibility_status(), "denied")

    def test_screen_recording_status(self):
        with Sys(quartz=FakeQuartz(screen_ok=False)):
            self.assertEqual(permissions.screen_recording_status(), "denied")
        with Sys(quartz=FakeQuartz(screen_ok=True)):
            self.assertEqual(permissions.screen_recording_status(), "granted")
        with Sys(quartz=SimpleNamespace()):                   # macOS before 10.15 has no such call
            self.assertEqual(permissions.screen_recording_status(), "unknown")

    def test_asking_for_the_camera_only_when_it_was_never_asked(self):
        av = FakeAV(video=0)
        with Sys(av=av):
            permissions.request_camera()
        self.assertEqual(av.requested, ["vide"])
        av = FakeAV(video=2)
        with Sys(av=av):
            self.assertEqual(permissions.request_camera(), "denied")
        self.assertEqual(av.requested, [])                    # asking again would do nothing — the user must use Settings

    def test_request_waits_for_the_answer(self):
        av = FakeAV(video=0)
        ticks = {"n": 0}

        def sleep(_):
            ticks["n"] += 1
            if ticks["n"] == 2:
                av.state["vide"] = 3
        with Sys(av=av), patch.object(permissions.time, "sleep", sleep):
            self.assertEqual(permissions.request_camera(wait=5), "granted")

    def test_settings_pane_is_opened_with_the_right_anchor(self):
        with Sys() as s:
            self.assertTrue(permissions.open_settings("camera"))
            self.assertFalse(permissions.open_settings("nonsense"))
        self.assertEqual(s.ran("open")[0][1], "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera")

    def test_instructions_name_the_right_settings_app_for_the_macos(self):
        self.assertIn("System Settings → Privacy & Security → Camera", permissions.where_in_settings("camera", "14.1"))
        self.assertIn("System Preferences → Security & Privacy → Privacy → Camera", permissions.where_in_settings("camera", "12.3"))

    def test_fix_text_says_what_to_click(self):
        with patch.object(permissions, "host_name", lambda: "G.I.L."):
            self.assertEqual(permissions.fix_text("camera", "granted"), "")
            denied = permissions.fix_text("accessibility", "denied", "14.0")
            self.assertIn("switch it ON", denied)
            self.assertIn("G.I.L.", denied)
            self.assertIn("Accessibility", denied)
            self.assertIn("Ask for access", permissions.fix_text("camera", "not_asked"))
            self.assertIn("restriction", permissions.fix_text("camera", "restricted"))

    def test_host_is_the_app_when_packaged_and_the_terminal_otherwise(self):
        with patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            self.assertEqual(permissions.host_name(), "GIL")
        with patch.object(paths, "bundle_path", lambda: None), patch.dict(os.environ, {"TERM_PROGRAM": "Apple_Terminal"}):
            self.assertEqual(permissions.host_name(), "Terminal")


class TestVolume(unittest.TestCase):

    SETTINGS = "output volume:40, input volume:75, alert volume:100, output muted:false"

    def test_reads_volume_and_mute(self):
        with Sys(run={"osascript": (0, self.SETTINGS + "\n", "")}):
            self.assertEqual(system.get_volume(), (40, False))
        with Sys(run={"osascript": (0, "output volume:missing value, input volume:3, alert volume:5, output muted:missing value", "")}):
            vol, muted = system.get_volume()
            self.assertIsNone(vol)

    def test_up_and_down_by_ten_and_clamped(self):
        with Sys(run={"osascript": (0, self.SETTINGS, "")}) as s:
            self.assertEqual(system.run_quick("volume_up"), (True, "Volume 50%"))
            self.assertEqual(system.run_quick("volume_down"), (True, "Volume 30%"))
        self.assertIn("set volume output volume 50", s.calls[1][2])
        with Sys(run={"osascript": (0, "output volume:98, input volume:1, alert volume:1, output muted:false", "")}) as s:
            self.assertEqual(system.change_volume(+10), (True, "Volume 100%"))

    def test_a_speaker_with_no_volume_control_says_so(self):
        with Sys(run={"osascript": (0, "output volume:missing value, input volume:1, alert volume:1, output muted:missing value", "")}):
            ok, msg = system.change_volume(+10)
        self.assertFalse(ok)
        self.assertIn("volume buttons", msg)

    def test_mute_toggles_from_the_real_state(self):
        with Sys(run={"osascript": (0, self.SETTINGS, "")}) as s:
            self.assertEqual(system.toggle_mute(), (True, "Muted"))
        self.assertIn("set volume with output muted", s.calls[-1][2])
        muted = self.SETTINGS.replace("muted:false", "muted:true")
        with Sys(run={"osascript": (0, muted, "")}) as s:
            self.assertEqual(system.toggle_mute(), (True, "Unmuted"))
        self.assertIn("without output muted", s.calls[-1][2])

    def test_osascript_failure_is_reported(self):
        with Sys(run={"osascript": (1, "", "boom")}):
            self.assertFalse(system.set_volume(30)[0])


class TestKeysAndScreen(unittest.TestCase):

    def test_media_key_needs_accessibility(self):
        with Sys(appsvc=FakeAppServices(trusted=False), appkit=FakeAppKit(), quartz=FakeQuartz()), \
             patch.object(permissions, "host_name", lambda: "G.I.L."):
            ok, msg = system.media("play_pause")
        self.assertFalse(ok)
        self.assertIn("Accessibility", msg)

    def test_media_key_posts_down_then_up_with_the_right_code(self):
        q, ak = FakeQuartz(), FakeAppKit()
        with Sys(appsvc=FakeAppServices(trusted=True), appkit=ak, quartz=q):
            self.assertEqual(system.media("next_track"), (True, "Next track"))
            self.assertEqual(system.media("prev_track"), (True, "Previous track"))
        self.assertEqual([d >> 16 for _, d in ak.media_events], [17, 17, 18, 18])
        self.assertEqual([(d >> 8) & 0xFF for _, d in ak.media_events][:2], [0xA, 0xB])     # key down, key up
        self.assertTrue(all(sub == 8 for sub, _ in ak.media_events))
        self.assertEqual(len(q.events), 4)

    def test_lock_uses_the_keyboard_shortcut_when_allowed(self):
        q = FakeQuartz()
        with Sys(appsvc=FakeAppServices(trusted=True), quartz=q) as s:
            self.assertEqual(system.lock_screen(), (True, "Screen locked"))
        self.assertEqual([e["key"] for e in q.events], [12, 12])
        self.assertEqual(q.events[0]["flags"], system.FLAG_CTRL | system.FLAG_CMD)
        self.assertEqual(s.ran("pmset"), [])

    def test_lock_falls_back_to_sleeping_the_display(self):
        with Sys(appsvc=FakeAppServices(trusted=False), quartz=FakeQuartz()) as s:
            ok, msg = system.lock_screen()
        self.assertTrue(ok)
        self.assertEqual(s.ran("pmset")[0][1], "displaysleepnow")
        self.assertIn("password", msg)

    def test_show_desktop_hides_visible_apps_then_brings_them_back(self):
        a, b = FakeApp(10, "com.apple.Safari"), FakeApp(11, "com.apple.finder")
        c, d = FakeApp(12, "com.x.agent", policy=1), FakeApp(13, "com.x.hidden", hidden=True)
        me = FakeApp(os.getpid(), "com.gil")
        system._hidden_pids.clear()
        with Sys(appkit=FakeAppKit([a, b, c, d, me])):
            ok, msg = system.show_desktop()
            self.assertTrue(ok)
            self.assertEqual((a.hide_calls, b.hide_calls, c.hide_calls, d.hide_calls, me.hide_calls), (1, 0, 0, 0, 0))
            self.assertIn("again", msg)
            self.assertEqual(system.show_desktop(), (True, "Apps are back"))
            self.assertEqual((a.unhide_calls, d.unhide_calls), (1, 0))             # only what WE hid comes back
        system._hidden_pids.clear()

    def test_screenshot_uses_screencapture_into_pictures(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            def fake(cmd):
                Path(cmd[-1]).write_bytes(b"png")
                return (0, "", "")
            with Sys(quartz=FakeQuartz(screen_ok=True), run={"screencapture": fake}) as s:
                ok, msg = system.screenshot(tmp, now=__import__("datetime").datetime(2026, 1, 2, 3, 4, 5))
            self.assertTrue(ok)
            self.assertTrue((tmp / "GIL_20260102_030405.png").exists())
            self.assertEqual(s.ran("screencapture")[0][1], "-x")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_screenshot_without_screen_recording_asks_macos_to_do_it(self):
        q = FakeQuartz(screen_ok=False)
        with Sys(quartz=q, appsvc=FakeAppServices(trusted=True)) as s:
            ok, msg = system.screenshot(Path(tempfile.gettempdir()))
        self.assertTrue(ok)
        self.assertEqual(s.ran("screencapture"), [])                    # it would only have captured the wallpaper
        self.assertEqual([e["key"] for e in q.events], [20, 20])
        self.assertEqual(q.events[0]["flags"], system.FLAG_CMD | system.FLAG_SHIFT)

    def test_screenshot_with_nothing_allowed_says_what_to_switch_on(self):
        with Sys(quartz=FakeQuartz(screen_ok=False), appsvc=FakeAppServices(trusted=False)):
            ok, msg = system.screenshot(Path(tempfile.gettempdir()))
        self.assertFalse(ok)
        self.assertIn("Screen Recording", msg)

    def test_notification_text_is_escaped_not_pasted_raw(self):
        with Sys() as s:
            system.notify('He said "hi"', 'a\\b\nc')
        script = s.calls[0][2]
        self.assertIn('\\"hi\\"', script)
        self.assertNotIn("\n", script)

    def test_unknown_action_is_none_so_callers_can_tell(self):
        self.assertIsNone(system.run_quick("dnd_toggle"))


class TestPointer(unittest.TestCase):

    def test_screen_size_is_in_points_not_pixels(self):
        with Sys(quartz=FakeQuartz(screen=(1440, 900))):            # a Retina MacBook: 2880x1800 pixels
            self.assertEqual(pointer.screen_size(), (1440, 900))
        with Sys():
            self.assertEqual(pointer.screen_size(), (1440, 900))    # a sane default when Quartz is missing

    def test_move_posts_a_move_and_a_drag_while_the_button_is_down(self):
        q = FakeQuartz()
        with Sys(quartz=q):
            p = pointer.MacPointer()
            p.moveTo(300, 200)
            p.mouseDown()
            p.moveTo(310, 205)
            p.mouseUp()
        self.assertEqual(q.kinds(), [5, 1, 6, 2])
        self.assertEqual(q.events[0]["pos"], (300.0, 200.0))

    def test_a_click_is_down_then_up_at_the_pointer(self):
        q = FakeQuartz(loc=(50.0, 60.0))
        with Sys(quartz=q):
            pointer.MacPointer().click()
        self.assertEqual(q.kinds(), [1, 2])
        self.assertEqual(q.events[0]["pos"], (50.0, 60.0))

    def test_two_quick_clicks_in_one_place_are_a_double_click(self):
        q, now = FakeQuartz(), {"t": 100.0}
        with Sys(quartz=q):
            p = pointer.MacPointer(clock=lambda: now["t"])
            p.click()
            now["t"] += 0.3
            p.click()
            now["t"] += 2.0
            p.click()
        counts = [e["fields"].get(1) for e in q.events if e["kind"] == 1]
        self.assertEqual(counts, [1, 2, 1])

    def test_right_click_uses_the_right_button(self):
        q = FakeQuartz()
        with Sys(quartz=q):
            pointer.MacPointer().rightClick()
        self.assertEqual(q.kinds(), [3, 4])
        self.assertTrue(all(e["button"] == 1 for e in q.events))

    def test_position_reads_the_real_pointer(self):
        with Sys(quartz=FakeQuartz(loc=(12.7, 99.2))):
            self.assertEqual(pointer.MacPointer().position(), (12, 99))

    def test_without_quartz_nothing_crashes(self):
        with Sys():
            p = pointer.MacPointer()
            p.moveTo(1, 2); p.click(); p.rightClick(); p.mouseDown(); p.mouseUp()
            self.assertEqual(p.position(), (1, 2))

    def test_control_needs_accessibility_and_says_so(self):
        with Sys(appsvc=FakeAppServices(trusted=False)), patch.object(permissions, "host_name", lambda: "G.I.L."):
            ok, why = pointer.can_control()
        self.assertFalse(ok)
        self.assertIn("Accessibility", why)


class TestAVFoundationWithoutItsWrapper(unittest.TestCase):
    """Some Intel Macs cannot load pyobjc's AVFoundation wrapper (its CoreMedia part needs a missing Swift library):
    the permission questions must still work, straight from the system framework."""

    def setUp(self):
        self.calls = []
        calls = self.calls
        fake_objc = types.ModuleType("objc")
        fake_objc.loadBundle = lambda name, ns, bundle_path=None: calls.append(("loadBundle", name, bundle_path))
        fake_objc.lookUpClass = lambda name: calls.append(("lookUpClass", name)) or "AVCaptureDevice-class"
        fake_objc.registerMetaDataForSelector = lambda cls, sel, meta: calls.append(("meta", cls, sel, meta))
        self._patches = [patch.dict(sys.modules, {"objc": fake_objc, "AVFoundation": None}),   # None = "import fails"
                         patch.object(native, "_cache", {})]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()

    def test_it_falls_back_to_the_system_framework(self):
        av = native.get("AVFoundation")
        self.assertIsNotNone(av)
        self.assertEqual(av.AVCaptureDevice, "AVCaptureDevice-class")
        self.assertEqual((av.AVMediaTypeVideo, av.AVMediaTypeAudio), ("vide", "soun"))
        self.assertIn(("loadBundle", "AVFoundation", "/System/Library/Frameworks/AVFoundation.framework"), self.calls)

    def test_the_one_callback_is_described_to_pyobjc(self):
        native.get("AVFoundation")
        meta = [c for c in self.calls if c[0] == "meta"][0]
        self.assertEqual((meta[1], meta[2]), (b"AVCaptureDevice", b"requestAccessForMediaType:completionHandler:"))
        callback = meta[3]["arguments"][3]["callable"]
        self.assertEqual(callback["retval"], {"type": b"v"})
        self.assertEqual(callback["arguments"][1], {"type": b"Z"})              # (granted: BOOL)

    def test_without_pyobjc_at_all_it_is_simply_missing(self):
        with patch.dict(sys.modules, {"objc": None}):
            self.assertIsNone(native.get("AVFoundation"))


class TestLinks(unittest.TestCase):

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self._p = patch.object(links, "_home", lambda: self.home)
        self._p.start()
        self._sys = patch.object(links, "SYSTEM_APPLICATIONS", self.home / "System Applications")   # not this Mac's own
        self._sys.start()

    def tearDown(self):
        self._sys.stop()
        self._p.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def _install(self, app):
        (self.home / "Applications" / f"{app}.app").mkdir(parents=True)

    def _profiles(self, app_dir, data):
        d = self.home / "Library" / "Application Support" / Path(*app_dir)
        d.mkdir(parents=True)
        (d / "Local State").write_text(json.dumps(data), encoding="utf-8")

    CHROME_STATE = {"profile": {"last_used": "Profile 1", "info_cache": {
        "Default": {"name": "Person 1", "user_name": ""},
        "Profile 1": {"name": "Dad", "gaia_name": "Dad G", "user_name": "dad@example.com"}}}}

    def test_default_browser_is_read_from_launch_services(self):
        d = self.home / "Library" / "Preferences" / "com.apple.LaunchServices"
        d.mkdir(parents=True)
        with open(d / "com.apple.launchservices.secure.plist", "wb") as fh:
            plistlib.dump({"LSHandlers": [{"LSHandlerURLScheme": "mailto", "LSHandlerRoleAll": "com.apple.mail"},
                                          {"LSHandlerURLScheme": "https", "LSHandlerRoleAll": "com.google.chrome"}]}, fh)
        self.assertEqual(links.default_browser(), "chrome")

    def test_default_browser_is_safari_when_nothing_is_chosen(self):
        self.assertEqual(links.default_browser(), "safari")

    def test_installed_browsers_have_profiles_and_safari_cannot_pick_one(self):
        self._install("Google Chrome")
        self._profiles(("Google", "Chrome"), self.CHROME_STATE)
        found = {b["id"]: b for b in links.installed_browsers()}
        self.assertEqual(set(found), {"chrome", "safari"})
        self.assertEqual([p["dir"] for p in found["chrome"]["profiles"]], ["Profile 1", "Default"])   # last used first
        self.assertTrue(found["chrome"]["can_pick_profile"])
        self.assertFalse(found["safari"]["can_pick_profile"])
        self.assertEqual(links.google_account("chrome", "Profile 1"), "dad@example.com")
        self.assertIn("Dad G (dad@example.com)", links.describe("chrome", "Profile 1"))
        self.assertIn("current profile", links.describe("safari", ""))

    def test_a_chrome_link_opens_in_the_chosen_profile_with_a_fresh_open(self):
        self._install("Google Chrome")
        self._profiles(("Google", "Chrome"), self.CHROME_STATE)
        with Sys() as s:
            ok, msg = links.open_url("https://mail.google.com/mail/u/0/#inbox", "chrome", "Profile 1")
        self.assertTrue(ok)
        self.assertEqual(s.calls[0], [proc.OPEN, "-na", "Google Chrome", "--args", "--profile-directory=Profile 1",
                                      "https://mail.google.com/mail/u/0/#inbox"])

    def test_a_profile_that_is_not_in_the_browsers_list_is_never_passed_on(self):
        self._install("Google Chrome")
        self._profiles(("Google", "Chrome"), self.CHROME_STATE)
        with Sys() as s:
            links.open_url("https://a.com/", "chrome", "../../evil")
        self.assertNotIn("--profile-directory", " ".join(s.calls[0]))

    def test_safari_and_firefox_just_open_the_page(self):
        with Sys() as s:
            links.open_url("https://a.com/", "safari", "whatever")
        self.assertEqual(s.calls[0], [proc.OPEN, "-a", "Safari", "https://a.com/"])

    def test_an_uninstalled_browser_falls_back_to_the_default(self):
        with Sys() as s:
            ok, _ = links.open_url("https://a.com/", "brave", "")
        self.assertTrue(ok)
        self.assertEqual(s.calls[0], [proc.OPEN, "https://a.com/"])

    def test_only_web_links_are_opened(self):
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "https://a.com/ b", "ftp://x", ""):
            with Sys() as s:
                self.assertFalse(links.open_url(bad, "safari", "")[0], bad)
            self.assertEqual(s.calls, [])

    def test_apps_by_name_path_and_link(self):
        with Sys() as s:
            self.assertTrue(links.open_app("Spotify")[0])
            self.assertEqual(s.calls[0], [proc.OPEN, "-a", "Spotify"])
        with Sys() as s:
            self.assertTrue(links.open_app("whatsapp://")[0])
            self.assertEqual(s.calls[0], [proc.OPEN, "whatsapp://"])

    def test_a_missing_app_is_said_plainly(self):
        with Sys(run={"open": (1, "", "Unable to find application")}):
            ok, msg = links.open_app("NoSuchApp")
        self.assertFalse(ok)
        self.assertIn("NoSuchApp", msg)

    def test_dangerous_targets_are_refused(self):
        for bad in ("-a /bin/sh", "--args x", "file:///etc/passwd", "javascript:1", "/bin/ls", "/Applications/NotThere.app", ""):
            with Sys() as s:
                self.assertFalse(links.open_app(bad)[0], bad)
            self.assertEqual(s.calls, [], bad)

    def test_an_app_path_must_be_a_real_app_folder(self):
        app = self.home / "Applications" / "Real.app"
        app.mkdir(parents=True)
        with Sys() as s:
            self.assertTrue(links.open_app(str(app))[0])
        self.assertEqual(s.calls[0], [proc.OPEN, str(app)])

    def test_open_binding_dispatches(self):
        with Sys() as s:
            links.open_binding({"type": "open_url", "target": "https://a.com/"}, {"browser": "safari"})
            links.open_binding({"type": "open_app", "target": "Notes"}, {})
            self.assertFalse(links.open_binding({"type": "none"}, {})[0])
        self.assertEqual(len(s.calls), 2)


class TestProc(unittest.TestCase):

    def test_missing_command_and_timeout_are_codes_not_exceptions(self):
        import subprocess
        with patch.object(proc.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(proc.run(["/nope"])[0], 127)
        with patch.object(proc.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(proc.run(["x"])[0], 124)
        with patch.object(proc.subprocess, "run", side_effect=PermissionError("no")):
            self.assertEqual(proc.run(["x"])[0], 126)

    def test_commands_are_always_argument_lists_never_a_shell(self):
        with patch.object(proc.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="o", stderr="")
            proc.run(["/usr/bin/open", "a b; rm -rf /"])
        self.assertIsInstance(run.call_args[0][0], list)
        self.assertNotIn("shell", run.call_args[1])


if __name__ == "__main__":
    unittest.main()
