"""
The real conversation engine, talking through the real MacWindow, in a process that pretends to be a Mac (see
tests/mac_pretend.py and tests/mac_engine_sim.py). The brain is scripted, no Mac program is really run, and everything the
engine writes goes to a throw-away folder. This is the seam the other Mac tests fake on one side or the other.
"""
import json, os, subprocess, sys, tempfile, shutil, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestTheEngineOnAMac(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.mkdtemp()
        try:
            done = subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "mac_engine_sim.py"), str(ROOT)],
                                  capture_output=True, text=True, timeout=240, cwd=tmp,
                                  env={k: v for k, v in os.environ.items() if not k.startswith("GIL_")})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        cls.stderr = done.stderr[-3000:]
        lines = [l for l in done.stdout.strip().splitlines() if l.startswith("{")]
        cls.result = json.loads(lines[-1]) if lines else {"errors": ["no result printed", done.stdout[-2000:], cls.stderr]}

    def test_it_ran_without_an_error(self):
        self.assertEqual(self.result["errors"], [], self.stderr)

    def test_the_engine_starts_and_greets_the_person_by_the_name_they_chose(self):
        self.assertTrue(self.result["greeting"], self.result)
        self.assertIn("Dad", self.result["greeting"][0])
        self.assertNotIn("Omri", self.result["greeting"][0])
        self.assertEqual(self.result["username"], "Dad")

    def test_the_window_is_wired_to_the_engine(self):
        self.assertEqual(self.result["engine_wired"], {"chat_send": True, "engine": True})

    def test_a_typed_question_is_answered_in_the_chat_and_out_loud(self):
        reply = "Owls can turn their heads almost three quarters of the way round."
        self.assertIn(["gil", reply], self.result["after_question"]["chat"])
        self.assertIn(reply, self.result["after_question"]["spoken"])
        self.assertEqual(self.result["brain_saw"][0], "tell me something about owls")

    def test_a_link_the_brain_asks_for_is_opened_with_the_mac_opener(self):
        self.assertIn("Opening that page for you.", self.result["after_action"]["spoken"])
        self.assertEqual(self.result["after_action"]["calls"], [["/usr/bin/open", "https://example.com/owls"]])

    def test_an_empty_answer_does_not_crash_or_speak(self):
        self.assertEqual(len(self.result["brain_saw"]), 3)
        said = self.result["after_action"]["spoken"]
        self.assertEqual(len(said), 3)                                       # the greeting and the two answers, nothing more

    def test_the_menu_bar_follows_what_the_engine_is_doing(self):
        self.assertEqual(self.result["states"][-2:], ["speaking", "listening"])

    def test_it_kept_its_files_in_the_folder_it_was_given(self):
        self.assertTrue(self.result["data_dir_is_the_given_one"], self.result)
        wrote = set(self.result["wrote_here"])
        self.assertIn("gil.log", wrote)                                      # the log, and the databases, are there…
        self.assertIn("gil_brain.db", wrote)                                 # …not in the project's own data folder


if __name__ == "__main__":
    unittest.main()
