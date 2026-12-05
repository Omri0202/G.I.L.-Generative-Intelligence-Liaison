"""
Two things decided when the app is built, not when it runs:

  * the address problem reports go to — a repository variable written into the app by the workflow, so the public source names
    nobody (this runs the workflow's own little script against a copy of the real file);
  * the app has a Dock icon, and clicking it opens the chat.
"""
import os, re, shutil, subprocess, sys, tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from mac import app as mac_app

ROOT = Path(__file__).resolve().parent.parent


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class TestTheReportAddressIsAddedAtBuildTime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github/workflows/mac.yml")
        lines = cls.workflow[cls.workflow.index("python - <<'PY'"):].splitlines()[1:]
        body = []
        for line in lines:
            if line.strip() == "PY":
                break
            body.append(line)
        cls.script = "\n".join(line[10:] if line.startswith(" " * 10) else line for line in body)

    def run_step(self, address):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "mac").mkdir()
            shutil.copy(ROOT / "mac" / "helper.py", tmp / "mac" / "helper.py")
            done = subprocess.run([sys.executable, "-c", self.script], cwd=tmp, capture_output=True, text=True,
                                  env={**os.environ, "GIL_HELPER_EMAIL": address})
            return done, (tmp / "mac" / "helper.py").read_text(encoding="utf-8")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_the_step_comes_before_the_build_and_reads_a_repository_variable(self):
        self.assertIn("${{ vars.GIL_HELPER_EMAIL }}", self.workflow)
        self.assertLess(self.workflow.index("Put the report address into this build"), self.workflow.index("name: Build GIL.app"))

    def test_the_source_and_the_workflow_name_nobody(self):
        self.assertNotRegex(self.workflow, r"[\w.+-]+@[\w-]+\.[\w.]+")
        self.assertRegex(read("mac/helper.py"), r'(?m)^HELPER_EMAIL = ""$')

    def test_an_address_is_written_into_the_copy_that_is_built(self):
        done, text = self.run_step("someone@example.com")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("HELPER_EMAIL = 'someone@example.com'", text)
        namespace = {}
        exec(compile(text, "helper.py", "exec"), namespace)
        self.assertEqual(namespace["HELPER_EMAIL"], "someone@example.com")

    def test_without_an_address_the_build_names_nobody(self):
        done, text = self.run_step("")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(text, read("mac/helper.py"))

    def test_something_that_is_not_an_address_stops_the_build(self):
        done, text = self.run_step("not an address")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(text, read("mac/helper.py"))


class TestTheDockIcon(unittest.TestCase):
    """The first person to try the app could not find it in the Dock: it was built as a menu-bar-only app."""

    def test_the_app_is_built_with_a_dock_icon(self):
        spec = read("mac/gil-app.spec")
        self.assertRegex(spec, r'"LSUIElement":\s*False')
        self.assertNotRegex(spec, r'"LSUIElement":\s*True')

    def test_the_readme_no_longer_says_there_is_no_dock_icon(self):
        text = read("mac/READ-ME-FIRST.txt").lower()
        self.assertNotIn("no icon in the dock", text)
        self.assertIn("dock", text)

    def fakes(self):
        added = {}

        class Target:
            pass
        objc = SimpleNamespace(
            _C_NSBOOL=b"Z",
            selector=lambda fn, selector=None, signature=None: SimpleNamespace(fn=fn, selector=selector, signature=signature),
            classAddMethods=lambda cls, methods: added.update(cls=cls, methods=methods))
        rumps = SimpleNamespace(rumps=SimpleNamespace(NSApp=Target))
        return objc, rumps, Target, added

    def test_clicking_the_dock_icon_opens_the_chat(self):
        objc, rumps, Target, added = self.fakes()
        clicked = threading.Event()
        with unittest.mock.patch.dict(sys.modules, {"objc": objc}):
            self.assertTrue(mac_app.install_dock_click(rumps, clicked.set, MagicMock()))
        self.assertIs(added["cls"], Target)
        method = added["methods"][0]
        self.assertEqual(method.selector, b"applicationShouldHandleReopen:hasVisibleWindows:")
        self.assertEqual(method.signature, b"Z@:@Z")                       # returns a yes/no, takes (app, has windows)
        self.assertTrue(method.fn(None, None, False))                      # "yes, handled": macOS does nothing more
        self.assertTrue(clicked.wait(2))

    def test_a_click_handler_that_fails_does_not_break_the_dock(self):
        objc, rumps, Target, added = self.fakes()

        def boom():
            raise RuntimeError("x")
        with unittest.mock.patch.dict(sys.modules, {"objc": objc}):
            mac_app.install_dock_click(rumps, boom, MagicMock())
        self.assertTrue(added["methods"][0].fn(None, None, True))

    def test_without_pyobjc_it_just_does_nothing(self):
        log = MagicMock()
        with unittest.mock.patch.dict(sys.modules, {"objc": None}):
            self.assertFalse(mac_app.install_dock_click(SimpleNamespace(), lambda: None, log))

    def test_the_menu_app_installs_it_with_the_chat_as_the_click(self):
        source = read("mac/app.py")
        self.assertRegex(source, r"install_dock_click\(rumps,\s*ctl\.open_chat")


if __name__ == "__main__":
    import unittest.mock
    unittest.main()
