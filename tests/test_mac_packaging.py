"""
The files that make GIL.app (spec, build scripts, the workflow, the README) can only really be run on a Mac.
These tests catch the mistakes that don't need a Mac to spot: a model address that drifted, a permission
text that went missing, a README that no longer matches what the gestures do.
"""
import sys, os, re, ast, unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gesture_catalog as cat
from mac import VERSION, camera_worker, paths

ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestSpec(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.spec = read("mac/gil-app.spec")

    def test_the_spec_is_valid_python(self):
        ast.parse(self.spec)

    def test_the_questions_macos_asks_are_explained_in_plain_words(self):
        for key in ("NSCameraUsageDescription", "NSMicrophoneUsageDescription", "NSAppleEventsUsageDescription"):
            m = re.search(rf'"{key}":\s*"([^"]{{30,}})', self.spec)
            self.assertIsNotNone(m, key)
        self.assertIn("never saved or sent", self.spec)               # the promise the camera question makes

    def test_it_is_a_menu_bar_app_for_macos_11_and_up(self):
        self.assertRegex(self.spec, r'"LSUIElement":\s*False')
        self.assertIn('"LSMinimumSystemVersion": "11.0"', self.spec)
        self.assertEqual(paths.APP_NAME, "GIL")
        self.assertIn('name="GIL.app"', self.spec)

    def test_the_app_carries_its_pages_and_the_hand_model_and_nothing_personal(self):
        self.assertIn('(str(ROOT / "web_chat"), "web_chat")', self.spec)
        self.assertIn("hand_landmarker.task", self.spec)
        for personal in ("face_db", "face_embeddings", "gil_config.json", "gmail_token", "gmail_credentials", ".env",
                         "spotify_cache", "chat_history.db"):
            self.assertNotIn(personal, self.spec, personal)

    def test_the_windows_only_and_unused_parts_are_left_out(self):
        for name in ("tkinter", "pyautogui", "pystray", "jax", "sentencepiece"):
            self.assertIn(f'"{name}"', self.spec, name)

    def test_the_parts_the_camera_needs_are_collected(self):
        for pkg in ("mediapipe", "cv2", "matplotlib", "Quartz", "AVFoundation", "AppKit", "rumps"):
            self.assertIn(f'"{pkg}"', self.spec, pkg)

    def test_every_shared_module_the_gesture_code_imports_is_named(self):
        for mod in ("gilplat", "logger", "gesture_platform", "gesture_classify", "gesture_catalog", "gesture_scan",
                    "gesture_links", "gesture_service", "gesture_hub", "gestures"):
            self.assertTrue((ROOT / f"{mod}.py").is_file(), mod)
            self.assertIn(f'"{mod}"', self.spec, mod)

    def test_the_entry_point_runs_the_app(self):
        entry = read("mac/entry.py")
        ast.parse(entry)
        self.assertIn("from mac.app import main", entry)
        self.assertIn("freeze_support", entry)
        self.assertIn(f'(SPEC_DIR / "entry.py")', self.spec)

    def test_the_version_can_be_read_by_the_spec(self):
        init = read("mac/__init__.py")
        self.assertIsNotNone(re.search(r'VERSION\s*=\s*"([^"]+)"', init))
        self.assertTrue(re.fullmatch(r"\d+\.\d+\.\d+", VERSION))


class TestRequirements(unittest.TestCase):

    def test_mediapipe_is_installed_alone_without_its_unwanted_requirements(self):
        reqs, install = read("mac/requirements-mac.txt"), read("mac/install-deps.sh")
        self.assertNotRegex(reqs, r"(?m)^mediapipe")                   # a line here would drag in a second OpenCV, jax…
        self.assertRegex(install, r"install --no-deps mediapipe==0\.10\.21")
        self.assertIn("opencv-python-headless", reqs)
        self.assertNotRegex(reqs, r"(?m)^opencv-python(?!-headless)")
        self.assertRegex(reqs, r"(?m)^numpy[^\n]*<2")
        self.assertRegex(reqs, r"(?m)^protobuf[^\n]*<5")
        for needed in ("matplotlib", "absl-py", "attrs", "flatbuffers", "rumps", "pyobjc-framework-Quartz",
                       "pyobjc-framework-AVFoundation", "pyobjc-framework-ApplicationServices", "pyinstaller"):
            self.assertIn(needed, reqs, needed)

    def test_one_python_for_both_chips(self):
        self.assertIn("3.12", read("mac/requirements-mac.txt"))
        self.assertIn('python-version: "3.12"', read(".github/workflows/mac.yml"))
        self.assertIn("python3.12", read("mac/install-deps.sh"))


class TestScripts(unittest.TestCase):

    def test_they_stop_at_the_first_error(self):
        for rel in ("mac/build-app.sh", "mac/install-deps.sh", "mac/make-icns.sh"):
            text = read(rel)
            self.assertTrue(text.startswith("#!/bin/bash"), rel)
            self.assertIn("set -euo pipefail", text, rel)
            self.assertNotIn("\r", text, rel)                          # CRLF would break them on a Mac

    def test_the_model_is_fetched_from_the_same_place_the_app_would_fetch_it(self):
        self.assertIn(camera_worker.MODEL_URL, read("mac/build-app.sh"))
        self.assertIn(camera_worker.MODEL_URL, read(".github/workflows/mac.yml"))

    def test_the_icon_source_exists(self):
        self.assertIn("web_chat/gil_icon_512.png", read("mac/build-app.sh"))
        self.assertTrue((ROOT / "web_chat" / "gil_icon_512.png").is_file())

    def test_the_app_is_signed_and_zipped_the_mac_way(self):
        build = read("mac/build-app.sh")
        self.assertIn("codesign --force --deep --sign -", build)
        self.assertIn("ditto -c -k --sequesterRsrc --keepParent", build)
        self.assertIn('GIL-mac-$ARCH.zip', build)


class TestWorkflow(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.text = read(".github/workflows/mac.yml")

    def test_both_chips_are_built_on_real_macs(self):
        self.assertIn("macos-15", self.text)
        self.assertIn("macos-15-intel", self.text)
        self.assertIn("arch: arm64", self.text)
        self.assertIn("arch: x86_64", self.text)
        self.assertIn('test "$(uname -m)" = "${{ matrix.arch }}"', self.text)        # a wrong runner can't pass as the other chip

    def test_it_tests_then_builds_then_tests_the_built_app(self):
        order = [self.text.index(s) for s in ("name: Tests", "name: Build GIL.app", "(self-check)", "standing in for the camera")]
        self.assertEqual(order, sorted(order))
        self.assertIn("--self-check --allow-no-camera --no-save", self.text)
        self.assertIn("--camera-worker --source", self.text)
        self.assertIn("Hand model ready", self.text)

    def test_the_test_suites_it_runs_exist(self):
        for m in re.findall(r"tests/(test_[a-z_]+\.py)", self.text):
            self.assertTrue((ROOT / "tests" / m).is_file(), m)

    def test_it_never_publishes_anything(self):
        for word in ("gh release", "softprops", "create-release", "git push", "twine"):
            self.assertNotIn(word, self.text, word)

    def test_it_runs_on_the_mac_branch_and_by_hand(self):
        self.assertIn("workflow_dispatch", self.text)
        self.assertIn("branches: [mac-port]", self.text)

    def test_the_readme_travels_with_the_app(self):
        self.assertIn("READ-ME-FIRST.txt", self.text)
        self.assertTrue((ROOT / "mac" / "READ-ME-FIRST.txt").is_file())


class TestReadmeForTheUser(unittest.TestCase):
    """The README tells a non-technical person what each gesture does. It must not drift from the defaults."""

    @classmethod
    def setUpClass(cls):
        cls.text = read("mac/READ-ME-FIRST.txt")
        cls.low = cls.text.lower()

    KEYWORD = {"volume_up": "volume up", "volume_down": "volume down", "play_pause": "play / pause", "mute_toggle": "mute",
               "screenshot": "screenshot", "next_track": "next song", "prev_track": "previous song",
               "show_desktop": "show the desktop"}

    def test_every_default_gesture_is_described_next_to_its_name(self):
        for g in cat.GESTURES:
            binding = cat.default_bindings_for(True)[g["id"]]
            kw = self.KEYWORD[binding["action"]]
            lines = [l.lower() for l in self.text.splitlines() if l.lower().lstrip(' "•').startswith(g["name"].lower())]
            self.assertTrue(any(kw in l for l in lines), f"{g['name']} should say '{kw}' — has {lines}")

    def test_the_two_hand_gestures_and_the_pointer_are_described(self):
        for needle in ("both hands, fists", "lock the screen", "both hands, thumbs up", "volume to maximum",
                       "cursor mode", "pinch", "right-click", "leave cursor mode"):
            self.assertIn(needle, self.low, needle)

    def test_it_walks_through_getting_past_gatekeeper_on_old_and_new_macs(self):
        for needle in ("control", "open anyway", "privacy & security", "xattr -dr com.apple.quarantine /applications/gil.app",
                       "applications"):
            self.assertIn(needle, self.low, needle)

    def test_it_names_each_permission_and_the_buttons_on_the_setup_page(self):
        for needle in ("camera", "accessibility", "screen recording", "ask for access", "open the settings page",
                       "start the camera test", "copy report", "turn gestures on"):
            self.assertIn(needle, self.low, needle)

    def test_the_menu_items_it_names_are_the_real_ones(self):
        app = read("mac/app.py")
        for item in ("Turn gestures on", "Setup & self-check", "Choose what each gesture does", "Copy report", "Quit G.I.L.",
                     "Send a problem report"):
            self.assertIn(item, app, item)
            self.assertIn(item.lower().replace(" &", " &"), self.low, item)

    def test_it_explains_the_problem_report_and_the_permission_helpers_by_the_names_on_the_buttons(self):
        for needle in ("send a problem report", "command + v", "show gil in finder", "start over for this one",
                       "not in the list", "a finder window"):
            self.assertIn(needle, self.low, needle)
        from mac import permissions, report
        self.assertEqual(f"Show {permissions.host_name()} in Finder", "Show GIL in Finder") if permissions.host_name() == "GIL" else None
        self.assertEqual(report.SUBJECT, "G.I.L. problem report")

    def test_it_has_no_jargon_a_person_would_stumble_on(self):
        text = self.low.replace("gil-mac-arm64.zip", "").replace("gil-mac-x86_64.zip", "")      # (the two file names to match)
        for word in ("pyinstaller", "arm64", "x86", "python", "entitlement", "tcc", "api"):
            self.assertNotIn(word, text, word)
        self.assertIn("gil-mac-arm64.zip", self.low)
        self.assertIn("gil-mac-x86_64.zip", self.low)

    def test_it_is_plain_text_a_mac_can_open(self):
        self.assertNotIn("\r", self.text)
        self.assertLess(max(len(l) for l in self.text.splitlines()), 110)


class TestTheRepositoryHasWhatTheAppImports(unittest.TestCase):
    """A file the app imports but git ignores works on the developer's PC and nowhere else (credentials.py once was)."""

    def test_every_module_the_code_imports_from_this_folder_is_in_git(self):
        import subprocess
        done = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
        if done.returncode != 0 or not done.stdout.strip():
            self.skipTest("not a git checkout")
        tracked = set(done.stdout.split())
        tracked_modules = {t[:-3] for t in tracked if t.endswith(".py") and "/" not in t}
        local_modules = {f.name[:-3] for f in ROOT.glob("*.py")}
        missing = {}
        for t in sorted(tracked):
            if not t.endswith(".py") or t.startswith("tests/"):
                continue
            tree = ast.parse((ROOT / t).read_text(encoding="utf-8-sig"))
            for n in ast.walk(tree):
                names = ([a.name.split(".")[0] for a in n.names] if isinstance(n, ast.Import)
                         else [n.module.split(".")[0]] if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module else [])
                for m in names:
                    if m in local_modules and m not in tracked_modules:
                        missing.setdefault(m, []).append(t)
        self.assertEqual(missing, {}, "imported but not in git (is it in .gitignore?)")


class TestForAnyoneToUse(unittest.TestCase):
    """The app is for anyone: it asks each person their name, and it never names the person who built it."""

    def texts(self):
        files = sorted((ROOT / "mac").glob("*.py")) + [ROOT / "mac" / "READ-ME-FIRST.txt", ROOT / "web_chat" / "mac_setup.html",
                                                        ROOT / "web_chat" / "mac_check.html"]
        return [(f.name, f.read_text(encoding="utf-8-sig")) for f in files]

    def test_no_message_names_a_particular_person(self):
        for name, text in self.texts():
            self.assertNotRegex(text, r"\bOmri\b", name)
            self.assertNotRegex(text, r"\bDad\b", name)

    def test_the_help_messages_use_the_one_shared_wording(self):
        from mac.helper import HELPER
        self.assertIn("gave you", HELPER)
        for name in ("app.py", "checks.py", "faceonnx.py", "setup_flow.py"):
            self.assertIn("HELPER", (ROOT / "mac" / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
