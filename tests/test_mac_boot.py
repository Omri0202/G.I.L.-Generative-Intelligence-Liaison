"""
The whole Mac app starting up (tests/mac_boot_sim.py runs it in a process that pretends to be a Mac): the real menu-bar start-up
code, hub web server, sign-in, session, conversation engine and setup guide. Only the menu library, the microphone, speech and
the Mac's own programs are faked. Two starts: a brand-new Mac, and one where everything is already set up.
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_sim(scenario: str) -> dict:
    tmp = tempfile.mkdtemp()
    try:
        done = subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "mac_boot_sim.py"), str(ROOT), scenario],
                              capture_output=True, text=True, timeout=240, cwd=tmp,
                              env={k: v for k, v in os.environ.items() if not k.startswith("GIL_")})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    lines = [l for l in done.stdout.strip().splitlines() if l.startswith("{")]
    if not lines:
        return {"errors": ["no result printed", done.stdout[-1500:], done.stderr[-1500:]]}
    return json.loads(lines[-1])


class TestAFirstStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_sim("first")

    def test_it_starts_without_an_error(self):
        self.assertEqual(self.r["errors"], [], self.r)
        self.assertEqual(self.r["exit_code"], 0)

    def test_the_setup_guide_opens_by_itself_through_the_mac_opener(self):
        # in a browser window of its own if the Mac has Chrome/Edge/Brave ('open -na "Google Chrome" --args --app=URL'),
        # otherwise in the default browser ('open URL') — either way through /usr/bin/open and to the setup page
        asked = [" ".join(c) for c in self.r["opened"]]
        self.assertTrue(any(c.startswith("/usr/bin/open") and "http://127.0.0.1:" in c and "/setup" in c for c in asked), asked)

    def test_nothing_is_started_before_the_person_has_set_themselves_up(self):
        self.assertEqual(self.r["session_state"], "idle")
        self.assertEqual(self.r["spoken"], [])                              # G.I.L. does not talk to a stranger
        self.assertTrue(self.r["needs_setup"])

    def test_the_hub_serves_the_setup_page_and_its_questions(self):
        self.assertTrue(self.r["hub_port"])
        self.assertEqual(self.r["setup_page"], {"status": 200, "has_title": True})
        ids = [i for i, _ in self.r["setup_steps"]]
        self.assertEqual(ids, ["welcome", "you", "account", "face", "brain", "voice", "permissions", "gestures", "login",
                               "google", "extras", "finish"])
        states = dict(self.r["setup_steps"])
        for needed in ("you", "account", "brain"):
            self.assertEqual(states[needed], "todo")
        self.assertFalse(self.r["setup_complete"])

    def test_the_other_pages_are_there_too(self):
        self.assertEqual(self.r["pages"], {"/check": 200, "/": 200})

    def test_the_menu_bar_shows_the_app(self):
        self.assertTrue(self.r["menu_titles"])
        self.assertTrue(all(t.startswith("◈") for t in self.r["menu_titles"]), self.r["menu_titles"])

    def test_the_only_files_it_made_are_its_own_in_the_folder_it_was_given(self):
        self.assertEqual(set(self.r["files"]) - {"app.lock", "database", "gil.log"}, set(), self.r["files"])


class TestAReturningStart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_sim("returning")

    def test_it_starts_without_an_error(self):
        self.assertEqual(self.r["errors"], [], self.r)
        self.assertTrue(self.r["key_saved"])
        self.assertTrue(self.r["setup_complete_call"])

    def test_g_i_l_signs_the_person_in_and_runs(self):
        self.assertEqual(self.r["session_state"], "running", self.r.get("session_error"))
        self.assertEqual(self.r["session_error"], "")

    def test_it_greets_the_person_by_name_and_not_by_the_owners_name(self):
        self.assertEqual(len(self.r["spoken"]), 1)
        self.assertIn("Dad", self.r["spoken"][0])
        self.assertNotIn("Omri", self.r["spoken"][0])

    def test_no_setup_page_pops_up_for_someone_who_is_set_up(self):
        self.assertFalse(self.r["needs_setup"])
        self.assertFalse([c for c in self.r["opened"] if c[1].endswith("/setup")], self.r["opened"])

    def test_the_menu_bar_settles_on_the_plain_sign(self):
        self.assertEqual(self.r["menu_titles"][-1], "◈")

    def test_the_web_server_is_running(self):
        self.assertTrue(self.r["hub_port"], self.r)

    def test_the_setup_guide_remembers_what_was_done(self):
        states = dict(self.r.get("setup_steps") or [], **{})
        self.assertTrue(states, self.r)
        for done in ("you", "account", "brain", "finish"):
            self.assertEqual(states[done], "done", states)
        self.assertTrue(self.r["setup_complete"])

    def test_the_persons_files_are_kept_in_the_given_folder(self):
        for name in ("secrets.json", "user_profile.json", "mac_setup.json", "gil.log"):
            self.assertIn(name, self.r["files"])


if __name__ == "__main__":
    unittest.main()
