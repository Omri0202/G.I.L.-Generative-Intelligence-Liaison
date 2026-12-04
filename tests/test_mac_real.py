"""
Tests that need a REAL Mac (they are skipped everywhere else). Everything else about the Mac app is tested with macOS
faked; these check the assumptions behind the fakes against the real thing — the output format of `ioreg`, that the
launch-at-login file really is a valid property list, that the macOS frameworks load, that the setup guide builds on a
real Mac. They are run by the "Mac app" GitHub workflow on a real Apple-Silicon and a real Intel Mac.

They never need a camera, a microphone, or any permission: a build machine has none of those. Where a thing can only
work with a person present (a permission box, the screen picture) they only check that nothing crashes and that the
answer is one of the allowed ones.
"""
import os, plistlib, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

ON_MAC = sys.platform == "darwin"
mac_only = unittest.skipUnless(ON_MAC, "needs a real Mac")

if ON_MAC:
    from mac import desktop, launchd, native, permissions, pointer, proc, setup_flow, sysinfo, voice_out


@mac_only
class TestTheRealMac(unittest.TestCase):
    def test_this_is_a_mac_the_app_understands(self):
        self.assertTrue(sysinfo.macos_version())
        self.assertGreaterEqual(sysinfo.major(), 11)
        self.assertIn(sysinfo.machine(), ("arm64", "x86_64"))
        self.assertTrue(sysinfo.chip())
        self.assertGreater(sysinfo.memory_gb(), 0)

    def test_the_macos_frameworks_load(self):
        for name in ("Quartz", "AppKit", "Foundation", "AVFoundation", "ApplicationServices"):
            self.assertIsNotNone(native.get(name), f"{name} did not load — is pyobjc installed?")

    def test_the_screen_has_a_size(self):
        w, h = pointer.screen_size()
        self.assertGreater(w, 100)
        self.assertGreater(h, 100)

    def test_idle_time_is_read_from_the_real_ioreg(self):
        rc, out, _ = proc.run([desktop.IOREG, "-c", "IOHIDSystem", "-d", "4"], 10)
        self.assertEqual(rc, 0)
        idle = desktop.idle_seconds()
        self.assertIsInstance(idle, float)
        self.assertGreaterEqual(idle, 0.0)
        if "HIDIdleTime" in out:                   # a build machine may have no keyboard at all; a Mac with one must parse
            self.assertTrue(desktop._IDLE.search(out), "ioreg's HIDIdleTime line has a shape the app does not read")

    def test_the_clipboard_round_trips(self):
        before = desktop.clipboard_get()
        try:
            self.assertTrue(desktop.clipboard_set("gil clipboard test 123"))
            self.assertEqual(desktop.clipboard_get(), "gil clipboard test 123")
            self.assertTrue(desktop.clipboard_set("עברית ✓ ünïcode"))
            self.assertEqual(desktop.clipboard_get(), "עברית ✓ ünïcode")
        finally:
            desktop.clipboard_set(before)

    def test_applescript_runs_and_quoting_survives_it(self):
        rc, out, err = proc.osascript("return 6 * 7")
        self.assertEqual((rc, out.strip()), (0, "42"), err)
        nasty = 'he said "hi" \\ and left'
        rc, out, err = proc.osascript(f"return {desktop.applescript_quote(nasty)}")
        self.assertEqual((rc, out.strip()), (0, nasty), err)

    def test_the_login_item_is_a_valid_property_list(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            path = tmp / "com.omri.gil.login.plist"
            with open(path, "wb") as fh:
                plistlib.dump(launchd.plist_data(), fh)
            done = subprocess.run(["/usr/bin/plutil", "-lint", str(path)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            back = plistlib.loads(path.read_bytes())
            self.assertEqual(back["Label"], launchd.LABEL)
            self.assertIn(launchd.LOGIN_FLAG, back["ProgramArguments"])
            self.assertFalse(back["KeepAlive"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_system_programs_the_app_calls_are_where_it_expects(self):
        for p in (proc.OSASCRIPT, proc.OPEN, proc.SCREENCAPTURE, launchd.LAUNCHCTL, voice_out.AFPLAY, "/usr/bin/say",
                  "/usr/bin/pbcopy", "/usr/bin/pbpaste", "/usr/bin/codesign", "/usr/bin/plutil", desktop.IOREG):
            self.assertTrue(os.path.exists(p), f"{p} is not on this Mac")

    def test_every_permission_answers_with_a_known_state(self):
        known = {permissions.GRANTED, permissions.DENIED, permissions.NOT_ASKED, permissions.RESTRICTED, permissions.UNKNOWN}
        for kind in ("camera", "microphone", "accessibility", "screen", "input", "automation"):
            self.assertIn(permissions.status(kind), known, kind)

    def test_the_computer_can_speak_to_a_file(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            out = tmp / "hello.aiff"
            done = subprocess.run(["/usr/bin/say", "-o", str(out), "testing"], capture_output=True, timeout=60)
            if done.returncode != 0 or not out.is_file():
                self.skipTest("this machine has no speech voice installed")
            self.assertGreater(out.stat().st_size, 1000)
            self.assertIsInstance(voice_out.voices(), list)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_setup_guide_builds_on_a_real_mac(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with patch.dict(os.environ, {"GIL_DATA_DIR": str(tmp), "GIL_LOG_DIR": str(tmp)}), \
                    patch.object(setup_flow, "_config_get", lambda k, d=None: d), \
                    patch.object(setup_flow, "_config_set", lambda k, v: None):
                st = setup_flow.state()
            ids = [s["id"] for s in st["steps"]]
            self.assertEqual(ids, list(setup_flow.STEP_IDS))
            for s in st["steps"]:
                self.assertIn(s["status"], {"done", "todo", "skipped", "info", "fail"}, s["id"])
            self.assertTrue(st["needs_setup"])
            self.assertTrue(st["missing"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
