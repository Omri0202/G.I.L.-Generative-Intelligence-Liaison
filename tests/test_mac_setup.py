"""
The Mac app's first-run setup and sign-in: the guided steps, the keys file, the account, start-at-login, the
session that starts G.I.L. after sign-in, and the small "window" the rest of G.I.L. talks to. macOS is faked;
everything is written to throwaway folders.
"""
import sys, os, json, plistlib, shutil, tempfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from mac import accounts, checks, launchd, paths, permissions, secrets, session as session_mod, setup_flow, shell
from tests.macfakes import Sys

ROOT = Path(__file__).resolve().parent.parent
GOOD_KEY = "gsk_" + "a1B2c3D4" * 5


def wait_for(cond, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class _Data(unittest.TestCase):
    """A throwaway data folder, account database and environment for every test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gil_setup_test_"))
        import auth
        self.auth = auth
        self._p = [patch.dict(os.environ, {"GIL_DATA_DIR": str(self.tmp)}),
                   patch.object(auth, "DB_PATH", self.tmp / "gil.db"),
                   patch.object(setup_flow, "_on_complete", [])]
        for p in self._p:
            p.start()
        for k in ("GROQ_API_KEY", "GIL_USER", "TAVILY_API_KEY"):
            os.environ.pop(k, None)
        setup_flow._reset_jobs()
        self.perm = {"camera": "granted", "microphone": "granted", "accessibility": "granted", "screen": "not_asked",
                     "input": "not_asked", "automation": "not_asked"}
        self.config = {}                                           # never the real gil_config.json
        self._p2 = [patch.object(permissions, "status", lambda kind: self.perm.get(kind, "unknown")),
                    patch.object(permissions, "host_name", lambda: "G.I.L."),
                    patch.object(setup_flow, "_config_get", lambda k, d=None: self.config.get(k, d)),
                    patch.object(setup_flow, "_config_set", lambda k, v: self.config.update({k: v}) or True),
                    patch.object(setup_flow, "_gesture_prefs", lambda: {})]       # never the real gesture_prefs.json
        for p in self._p2:
            p.start()

    def tearDown(self):
        for p in reversed(self._p2 + self._p):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def step(self, step_id):
        return next(s for s in setup_flow.state()["steps"] if s["id"] == step_id)

    def make_account(self, name="Dad", password="correct horse 42"):
        ok, msg = accounts.create_account(name, password, password)
        self.assertTrue(ok, msg)


# ── the keys file ─────────────────────────────────────────────────────────────

class TestSecrets(_Data):
    def test_a_key_is_saved_read_back_and_made_live(self):
        ok, _ = secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.assertTrue(ok)
        self.assertEqual(secrets.get("GROQ_API_KEY"), GOOD_KEY)
        self.assertEqual(os.environ["GROQ_API_KEY"], GOOD_KEY)
        self.assertEqual(json.loads((self.tmp / "secrets.json").read_text())["GROQ_API_KEY"], GOOD_KEY)

    @unittest.skipIf(sys.platform == "win32", "file modes are a Mac/Linux thing")
    def test_the_file_is_private(self):
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.assertEqual((self.tmp / "secrets.json").stat().st_mode & 0o777, 0o600)

    def test_bad_keys_are_refused_with_a_plain_reason(self):
        for value, word in (("", "Paste"), ("abc def", "spaces"), ("sk-wrong" + "x" * 40, "gsk_"), ("gsk_short", "short")):
            ok, msg = secrets.set("GROQ_API_KEY", value)
            self.assertFalse(ok)
            self.assertIn(word, msg)
        self.assertFalse(secrets.set("lower_case", GOOD_KEY)[0])
        self.assertEqual(secrets.load(), {})

    def test_quotes_and_spaces_around_a_pasted_key_are_forgiven(self):
        self.assertTrue(secrets.set("GROQ_API_KEY", '  "' + GOOD_KEY + '"\n')[0])
        self.assertEqual(secrets.get("GROQ_API_KEY"), GOOD_KEY)

    def test_remove_and_apply_to_environ(self):
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        secrets.set("TAVILY_API_KEY", "tvly-" + "x" * 30)
        os.environ.pop("GROQ_API_KEY")
        os.environ["TAVILY_API_KEY"] = "mine"                      # a key the person set themselves wins
        self.assertEqual(secrets.apply_to_environ(), ["GROQ_API_KEY"])
        self.assertEqual(os.environ["TAVILY_API_KEY"], "mine")
        self.assertTrue(secrets.remove("GROQ_API_KEY"))
        self.assertNotIn("GROQ_API_KEY", os.environ)
        self.assertNotIn("GROQ_API_KEY", secrets.load())
        self.assertTrue(secrets.remove("GROQ_API_KEY"))            # removing what isn't there is fine

    def test_a_key_is_never_shown_in_full(self):
        shown = secrets.mask(GOOD_KEY)
        self.assertNotIn(GOOD_KEY[6:-6], shown)
        self.assertTrue(shown.startswith("gsk_") and shown.endswith(GOOD_KEY[-4:]))
        self.assertEqual(secrets.mask(""), "")
        self.assertNotIn("abcdefgh", secrets.mask("abcdefgh"))

    def test_a_damaged_file_reads_as_empty(self):
        (self.tmp / "secrets.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(secrets.load(), {})
        self.assertTrue(secrets.set("GROQ_API_KEY", GOOD_KEY)[0])    # and is repaired by the next save

    def test_verify_groq_translates_every_answer(self):
        def answer(code):
            return lambda *a, **k: SimpleNamespace(status_code=code)
        self.assertTrue(secrets.verify_groq("k", answer(200))[0])
        self.assertFalse(secrets.verify_groq("k", answer(401))[0])
        self.assertTrue(secrets.verify_groq("k", answer(429))[0])
        self.assertFalse(secrets.verify_groq("k", answer(500))[0])
        ok, msg = secrets.verify_groq("k", MagicMock(side_effect=OSError("down")))
        self.assertFalse(ok)
        self.assertTrue(msg.startswith(secrets.UNREACHABLE))


# ── the account ───────────────────────────────────────────────────────────────

class TestAccounts(_Data):
    def test_password_rules(self):
        P = accounts.password_problem
        self.assertEqual(P("correct horse 42", "Dad"), "")
        self.assertIn("at least", P("short"))
        self.assertIn("easy-to-guess", P("password1"))
        self.assertIn("easy-to-guess", P("gill2024"))               # the Windows default account's password is never allowed
        self.assertIn("same as your name", P("daddaddad", "Daddaddad"))
        self.assertIn("different", P("aaaaaaaaaaaa"))

    def test_create_sign_in_and_duplicates(self):
        self.assertFalse(accounts.has_account())
        self.make_account("Dad")
        self.assertTrue(accounts.has_account())
        self.assertEqual(accounts.usernames(), ["Dad"])
        self.assertEqual(accounts.sign_in("Dad", "correct horse 42"), "Dad")
        self.assertIsNone(accounts.sign_in("Dad", "wrong password"))
        ok, msg = accounts.create_account("Dad", "another pass 99", "another pass 99")
        self.assertFalse(ok)
        self.assertIn("already", msg)

    def test_mistakes_are_explained(self):
        self.assertIn("name", accounts.create_account("", "correct horse 42")[1])
        self.assertIn("not the same", accounts.create_account("Dad", "correct horse 42", "different one 1")[1])
        self.assertIn("too long", accounts.create_account("x" * 60, "correct horse 42")[1])
        self.assertFalse(accounts.has_account())

    def test_a_mac_never_has_the_windows_default_account(self):
        self.assertEqual(accounts.usernames(), [])
        self.assertIsNone(accounts.sign_in("Omri", "gill2024"))

    def test_the_password_is_never_stored_readable(self):
        self.make_account("Dad", "correct horse 42")
        self.assertNotIn(b"correct horse 42", (self.tmp / "gil.db").read_bytes())

    # a new password: knowing the old one, or proving who you are to macOS itself
    def test_changing_the_password_needs_the_old_one(self):
        self.make_account("Dad", "correct horse 42")
        new = {"new_password": "purple tractor 77", "new_confirm": "purple tractor 77"}
        r = setup_flow.do("account.change", {"password": "not it at all", **new})
        self.assertFalse(r["ok"])
        self.assertIn("forgot", r["message"])
        self.assertEqual(accounts.sign_in("Dad", "correct horse 42"), "Dad")            # nothing changed
        r = setup_flow.do("account.change", {"password": "correct horse 42", **new})
        self.assertTrue(r["ok"], r)
        self.assertIsNone(accounts.sign_in("Dad", "correct horse 42"))
        self.assertEqual(accounts.sign_in("Dad", "purple tractor 77"), "Dad")
        self.assertNotIn(b"purple tractor 77", (self.tmp / "gil.db").read_bytes())

    def test_a_weak_or_mistyped_new_password_is_refused_with_a_reason(self):
        self.make_account("Dad", "correct horse 42")
        for new, confirm, word in (("short", "short", "at least"), ("purple tractor 77", "purple tractor 78", "not the same"),
                                   ("password1", "password1", "easy-to-guess")):
            r = setup_flow.do("account.change", {"password": "correct horse 42", "new_password": new, "new_confirm": confirm})
            self.assertFalse(r["ok"])
            self.assertIn(word, r["message"])
        self.assertEqual(accounts.sign_in("Dad", "correct horse 42"), "Dad")

    def test_a_forgotten_password_is_replaced_only_after_macos_agrees(self):
        self.make_account("Dad", "correct horse 42")
        new = {"new_password": "purple tractor 77", "new_confirm": "purple tractor 77"}
        with Sys(run={"osascript": (1, "", "execution error: User canceled. (-128)")}) as s:
            r = setup_flow.do("account.reset", dict(new))
        self.assertFalse(r["ok"])
        self.assertIn("Cancelled", r["message"])
        self.assertEqual(accounts.sign_in("Dad", "correct horse 42"), "Dad")
        with Sys(run={"osascript": (1, "", "execution error: The administrator user name or password was incorrect. (-60007)")}):
            r = setup_flow.do("account.reset", dict(new))
        self.assertFalse(r["ok"])
        self.assertIn("log in to this Mac", r["message"])
        self.assertEqual(accounts.sign_in("Dad", "correct horse 42"), "Dad")
        with Sys(run={"osascript": (0, "", "")}) as s:
            r = setup_flow.do("account.reset", dict(new))
        self.assertTrue(r["ok"], r)
        self.assertIn("with administrator privileges", s.ran("osascript")[0][-1])
        self.assertIsNone(accounts.sign_in("Dad", "correct horse 42"))
        self.assertEqual(accounts.sign_in("Dad", "purple tractor 77"), "Dad")

    def test_macos_is_not_asked_for_a_password_that_would_be_refused_anyway(self):
        self.make_account("Dad", "correct horse 42")
        with Sys(run={"osascript": (0, "", "")}) as s:
            r = setup_flow.do("account.reset", {"new_password": "short", "new_confirm": "short"})
        self.assertFalse(r["ok"])
        self.assertEqual(s.ran("osascript"), [])

    def test_the_account_step_offers_all_three_and_promises_nothing_that_is_missing(self):
        self.make_account("Dad", "correct horse 42")
        st = self.step("account")
        self.assertEqual([a["id"] for a in st["actions"]], ["account.test", "account.change", "account.reset"])
        self.assertTrue(next(a for a in st["actions"] if a["id"] == "account.reset")["confirm"])
        self.assertNotIn("ask G.I.L. in the chat", st["note"])
        for a in st["actions"]:
            self.assertIn(a["id"], setup_flow._ACTIONS)
        self.assertIsNone(setup_flow.do("account.reset", {}).get("goto"))

    def test_there_is_nothing_to_reset_before_an_account_exists(self):
        self.assertFalse(setup_flow.do("account.reset", {"new_password": "purple tractor 77",
                                                         "new_confirm": "purple tractor 77"})["ok"])
        self.assertFalse(setup_flow.do("account.change", {"password": "x"})["ok"])


# ── start at login ────────────────────────────────────────────────────────────

class TestLaunchAgent(_Data):
    def setUp(self):
        super().setUp()
        self.agents = self.tmp / "LaunchAgents"
        self._la = [patch.object(launchd, "agents_dir", lambda: self.agents),
                    patch.object(os, "getuid", lambda: 501, create=True)]        # Windows has no getuid
        for p in self._la:
            p.start()

    def tearDown(self):
        for p in self._la:
            p.stop()
        super().tearDown()

    def test_the_packaged_app_is_opened_the_way_a_double_click_does_with_the_login_flag(self):
        with patch.object(paths, "bundle_path", lambda: Path("/Applications/G.I.L.app")):
            args = launchd.program_arguments()
        self.assertEqual(args, ["/usr/bin/open", "-a", str(Path("/Applications/G.I.L.app")), "--args", "--login"])

    def test_from_source_it_runs_the_module(self):
        with patch.object(paths, "bundle_path", lambda: None):
            args = launchd.program_arguments()
            data = launchd.plist_data()
        self.assertEqual(args[1:], ["-m", "mac", "--login"])
        self.assertIn("WorkingDirectory", data)

    def test_enable_writes_a_valid_plist_that_does_not_start_a_second_copy(self):
        with Sys() as s:
            ok, msg = launchd.enable()
        self.assertTrue(ok)
        self.assertEqual(s.ran("launchctl"), [])                    # the Mac reads it at the next login
        data = plistlib.loads(launchd.plist_path().read_bytes())
        self.assertEqual(data["Label"], launchd.LABEL)
        self.assertTrue(data["RunAtLoad"])
        self.assertFalse(data["KeepAlive"])                          # quitting G.I.L. means it stays quit
        self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(launchd.is_enabled())

    def test_disable_removes_it_and_is_safe_twice(self):
        launchd.enable()
        with Sys() as s:
            self.assertTrue(launchd.disable()[0])
            self.assertTrue(launchd.disable()[0])
        self.assertEqual(s.ran("launchctl")[0][1:], ["bootout", "gui/501/" + launchd.LABEL])
        self.assertFalse(launchd.is_enabled())

    def test_a_damaged_file_does_not_count_as_enabled(self):
        self.agents.mkdir(parents=True)
        launchd.plist_path().write_text("not a plist", encoding="utf-8")
        self.assertFalse(launchd.is_enabled())

    def test_an_unwritable_folder_is_explained(self):
        with patch.object(launchd, "agents_dir", lambda: self.tmp / "file.txt" / "x"):
            (self.tmp / "file.txt").write_text("a", encoding="utf-8")
            ok, msg = launchd.enable()
        self.assertFalse(ok)
        self.assertIn("couldn't", msg)


# ── the guided setup ──────────────────────────────────────────────────────────

class TestSetupSteps(_Data):
    def test_a_fresh_mac_has_every_step_in_order_and_needs_setup(self):
        st = setup_flow.state()
        self.assertEqual([s["id"] for s in st["steps"]], ["welcome", "you", "account", "face", "brain", "voice", "permissions",
                                                          "gestures", "login", "google", "extras", "finish"])
        self.assertTrue(st["needs_setup"])
        self.assertEqual(st["current"], "welcome")
        self.assertEqual(st["missing"], ["About you", "Your password", "G.I.L.'s brain"])
        self.assertEqual([s["id"] for s in st["steps"] if s["required"]], ["you", "account", "brain"])

    def test_every_step_explains_itself(self):
        for s in setup_flow.state()["steps"]:
            self.assertTrue(s["title"] and s["blurb"], s["id"])
            if s["id"] not in ("extras", "finish"):
                self.assertTrue(s["detail"] or s.get("items"), s["id"])

    def test_the_guide_moves_on_by_itself_as_steps_are_done(self):
        setup_flow.do("welcome.start")
        self.assertEqual(setup_flow.state()["current"], "you")
        setup_flow.do("you.save", {"name": "Dad"})
        self.assertEqual(setup_flow.state()["current"], "account")

    def test_you_saves_the_profile_and_the_name_is_used_everywhere(self):
        r = setup_flow.do("you.save", {"name": "  Dad  ", "language": "hebrew", "email": "dad@example.com"})
        self.assertTrue(r["ok"], r)
        prof = json.loads((self.tmp / "user_profile.json").read_text(encoding="utf-8"))
        self.assertEqual((prof["name"], prof["address_as"], prof["email"]), ("Dad", "Dad", "dad@example.com"))
        self.assertEqual(prof["fluent_in"], ["Hebrew", "English"])
        self.assertEqual((prof["tech_stack"], prof["daily_apps"], prof["main_project"]), ([], [], ""))   # nobody else's details
        self.assertEqual(os.environ["GIL_USER"], "Dad")
        self.assertEqual(self.step("you")["status"], "done")
        form = {f["name"]: f for f in self.step("you")["fields"]}
        self.assertEqual((form["name"]["value"], form["language"]["value"], form["email"]["value"]), ("Dad", "hebrew", "dad@example.com"))

    def test_you_checks_the_form(self):
        self.assertFalse(setup_flow.do("you.save", {"name": ""})["ok"])
        self.assertFalse(setup_flow.do("you.save", {"name": "x" * 50})["ok"])
        self.assertFalse(setup_flow.do("you.save", {"name": "Dad", "email": "not an email"})["ok"])
        self.assertFalse((self.tmp / "user_profile.json").exists())

    def test_an_existing_profile_keeps_what_else_it_had(self):
        (self.tmp / "user_profile.json").write_text(json.dumps({"hobbies": ["chess"], "tech_stack": ["x"]}), encoding="utf-8")
        setup_flow.do("you.save", {"name": "Dad"})
        prof = json.loads((self.tmp / "user_profile.json").read_text(encoding="utf-8"))
        self.assertEqual((prof["hobbies"], prof["tech_stack"]), (["chess"], ["x"]))

    def test_account_creation_signs_in_and_moves_to_the_face_step(self):
        r = setup_flow.do("account.create", {"username": "Dad", "password": "correct horse 42", "confirm": "correct horse 42"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["goto"], "face")
        self.assertEqual(self.step("account")["status"], "done")
        self.assertEqual(self.auth.get_saved_session(), "Dad")        # so G.I.L. opens at once after the setup
        self.assertTrue(setup_flow.do("account.test", {"password": "correct horse 42"})["ok"])
        self.assertFalse(setup_flow.do("account.test", {"password": "nope nope nope"})["ok"])

    def test_account_mistakes_are_explained_and_nothing_is_created(self):
        r = setup_flow.do("account.create", {"username": "Dad", "password": "short", "confirm": "short"})
        self.assertFalse(r["ok"])
        self.assertIn("at least", r["message"])
        self.assertFalse(accounts.has_account())

    # brain
    def test_the_brain_key_is_tested_before_it_is_kept(self):
        with patch.object(secrets, "verify_groq", return_value=(False, "Groq says this key isn't valid.")):
            r = setup_flow.do("brain.save", {"key": GOOD_KEY})
        self.assertFalse(r["ok"])
        self.assertEqual(secrets.get("GROQ_API_KEY"), "")
        with patch.object(secrets, "verify_groq", return_value=(True, "Groq accepted the key.")):
            r = setup_flow.do("brain.save", {"key": GOOD_KEY})
        self.assertTrue(r["ok"])
        self.assertEqual(secrets.get("GROQ_API_KEY"), GOOD_KEY)
        st = self.step("brain")
        self.assertEqual(st["status"], "done")
        self.assertNotIn(GOOD_KEY, json.dumps(setup_flow.state()))     # the page never gets the key back

    def test_no_internet_still_saves_the_key_but_says_it_could_not_check(self):
        with patch.object(secrets, "verify_groq", return_value=(False, secrets.UNREACHABLE + " Groq (OSError).")):
            r = setup_flow.do("brain.save", {"key": GOOD_KEY})
        self.assertTrue(r["ok"])
        self.assertIn("couldn't check", r["message"])
        self.assertEqual(secrets.get("GROQ_API_KEY"), GOOD_KEY)

    def test_a_badly_pasted_key_is_not_sent_anywhere(self):
        with patch.object(secrets, "verify_groq") as v:
            r = setup_flow.do("brain.save", {"key": "hello world"})
        self.assertFalse(r["ok"])
        v.assert_not_called()

    def test_brain_remove_and_check(self):
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        with patch.object(secrets, "verify_groq", return_value=(True, "Groq accepted the key.")):
            self.assertTrue(setup_flow.do("brain.check")["ok"])
            self.assertTrue(wait_for(lambda: setup_flow.state()["jobs"].get("brain_check", {}).get("ok")))
        self.assertTrue(setup_flow.do("brain.remove")["ok"])
        self.assertEqual(self.step("brain")["status"], "todo")

    def test_brain_open_uses_the_groq_page(self):
        with Sys() as s:
            self.assertTrue(setup_flow.do("brain.open")["ok"])
        self.assertEqual(s.ran("open")[0][-1], "https://console.groq.com/keys")

    # face
    def test_face_needs_the_account_then_the_files_then_the_camera(self):
        st = self.step("face")
        self.assertIn("password", st["detail"])
        self.make_account()
        self.assertIn("Download", self.step("face")["actions"][0]["label"])
        self.assertFalse(setup_flow.do("face.enrol")["ok"])             # files first
        with patch.object(setup_flow, "_face_models", lambda: True):
            self.assertIn("Register my face", [a["label"] for a in self.step("face")["actions"]])

    def test_the_face_files_download_shows_progress_and_finishes(self):
        seen = []

        def fake(progress, *a, **k):
            progress(5_000_000, 15_000_000)
            seen.append(setup_flow.state()["jobs"]["face_download"]["progress"])
            return True, "The face model is ready."
        with patch("mac.faceonnx.download_models", fake):
            self.assertTrue(setup_flow.do("face.download")["ok"])
            self.assertTrue(wait_for(lambda: setup_flow.state()["jobs"]["face_download"]["ok"]))
        self.assertAlmostEqual(seen[0], 1 / 3, places=2)
        self.assertIn("ready", setup_flow.state()["jobs"]["face_download"]["message"])

    def test_a_second_press_while_busy_does_nothing(self):
        gate = threading.Event()
        with patch("mac.faceonnx.download_models", lambda progress, *a, **k: (gate.wait(3), "done")):
            self.assertTrue(setup_flow.do("face.download")["ok"])
            self.assertFalse(setup_flow.do("face.download")["ok"])
            gate.set()
            setup_flow.wait_for_jobs()

    def test_enrolment_registers_the_account_name_and_says_what_went_wrong(self):
        self.make_account("Dad")
        fake = MagicMock()
        fake.enroll_user.return_value = True
        with patch.object(setup_flow, "_face_models", lambda: True), patch.dict(sys.modules, {"face_login": fake}):
            self.assertTrue(setup_flow.do("face.enrol")["ok"])
            setup_flow.wait_for_jobs()
        fake.enroll_user.assert_called_once_with("Dad")
        self.assertTrue(setup_flow.state()["jobs"]["face_enrol"]["ok"])
        fake.enroll_user.return_value = False
        with patch.object(setup_flow, "_face_models", lambda: True), patch.dict(sys.modules, {"face_login": fake}):
            setup_flow.do("face.enrol")
            setup_flow.wait_for_jobs()
        job = setup_flow.state()["jobs"]["face_enrol"]
        self.assertFalse(job["ok"])
        self.assertIn("camera", job["message"])

    def test_the_face_test_and_forget(self):
        (self.tmp / "face_embeddings.json").write_text(json.dumps({"Dad": [[0.1] * 4]}), encoding="utf-8")
        self.assertEqual(self.step("face")["items"][1]["status"], "done")
        fake = MagicMock()
        fake.scan_for_user.return_value = "Dad"
        with patch.dict(sys.modules, {"face_login": fake}):
            self.assertTrue(setup_flow.do("face.test")["ok"])
            setup_flow.wait_for_jobs()
        self.assertIn("I see you, Dad", setup_flow.state()["jobs"]["face_test"]["message"])
        self.assertTrue(setup_flow.do("face.forget")["ok"])
        self.assertEqual(setup_flow._face_names(), [])
        self.assertFalse(setup_flow.do("face.test")["ok"])

    # voice
    def test_voice_is_tested_both_ways_before_it_counts(self):
        self.assertEqual(self.step("voice")["status"], "todo")
        setup_flow.do("voice.heard_yes")
        self.assertEqual(self.step("voice")["status"], "todo")           # the microphone is still untested
        setup_flow._update(mic_ok=True)
        self.assertEqual(self.step("voice")["status"], "done")
        setup_flow.do("voice.heard_no")
        self.assertEqual(self.step("voice")["status"], "todo")
        self.assertEqual(self.step("voice")["items"][0]["status"], "fail")

    def test_speaking_test_says_when_the_voice_is_off(self):
        with patch.object(setup_flow, "_config_get", lambda k, d=None: False):
            setup_flow.do("voice.say")
            setup_flow.wait_for_jobs()
        self.assertIn("switched off", setup_flow.state()["jobs"]["voice_say"]["message"])

    def test_speaking_test_speaks_the_persons_name(self):
        setup_flow.do("you.save", {"name": "Dad"})
        spoken = []
        fake = SimpleNamespace(speak=lambda text: spoken.append(text) or True)
        with patch.object(setup_flow, "_config_get", lambda k, d=None: True), patch.dict(sys.modules, {"voice": fake}):
            setup_flow.do("voice.say")
            setup_flow.wait_for_jobs()
        self.assertIn("Dad", spoken[0])
        self.assertTrue(setup_flow.state()["jobs"]["voice_say"]["ok"])

    def test_the_microphone_test(self):
        import numpy as np
        talk = lambda secs: (np.sin(np.linspace(0, 400, 16000)) * 0.2).astype("float32")
        silence = lambda secs: np.zeros(16000, dtype="float32")
        ok, msg = setup_flow.mic_test(recorder=talk, transcribe=lambda a: "hello gil")
        self.assertTrue(ok)
        self.assertIn("hello gil", msg)
        ok, msg = setup_flow.mic_test(recorder=talk, transcribe=lambda a: "")
        self.assertTrue(ok)
        self.assertIn("works", msg)
        ok, msg = setup_flow.mic_test(recorder=silence)
        self.assertFalse(ok)
        self.assertIn("silence", msg)
        self.perm["microphone"] = "denied"
        self.assertIn("isn't allowed", setup_flow.mic_test(recorder=silence)[1])      # the likely reason is named
        ok, msg = setup_flow.mic_test(recorder=MagicMock(side_effect=OSError("no device")))
        self.assertFalse(ok)
        self.assertIn("Microphone", msg)

    def test_a_failed_transcription_does_not_fail_the_microphone(self):
        import numpy as np
        talk = lambda secs: np.full(16000, 0.3, dtype="float32")
        self.assertTrue(setup_flow.mic_test(recorder=talk, transcribe=MagicMock(side_effect=RuntimeError("net")))[0])

    def test_voice_choices_are_saved_through_the_config_and_unknown_voices_refused(self):
        saved = {}
        with patch.object(setup_flow, "_config_set", lambda k, v: saved.update({k: v}) or True):
            self.assertTrue(setup_flow.do("voice.save", {"voice_enabled": "off", "tts_voice": "he-IL-AvriNeural"})["ok"])
            self.assertFalse(setup_flow.do("voice.save", {"voice_enabled": "on", "tts_voice": "evil"})["ok"])
        self.assertEqual(saved, {"voice_enabled": False, "tts_voice": "he-IL-AvriNeural"})

    # permissions
    def test_permissions_step_lists_all_six_and_names_what_is_missing(self):
        self.perm.update(camera="denied", microphone="not_asked")
        st = self.step("permissions")
        self.assertEqual(st["status"], "todo")
        self.assertEqual([i["kind"] for i in st["perm_items"]], ["camera", "microphone", "accessibility", "screen", "input", "automation"])
        cam = st["perm_items"][0]
        self.assertEqual(cam["status"], "todo")
        self.assertEqual([b["id"] for b in cam["buttons"]], ["perm.settings:camera"])                  # denied: only Settings helps
        mic = st["perm_items"][1]
        self.assertEqual([b["id"] for b in mic["buttons"]], ["perm.request:microphone", "perm.settings:microphone"])
        self.assertTrue(all(i["status"] != "todo" for i in st["perm_items"][3:]))                       # optional ones never block
        self.perm.update(camera="granted", microphone="granted")
        self.assertEqual(self.step("permissions")["status"], "done")

    def test_permission_buttons_reuse_the_self_check_actions(self):
        with patch.object(permissions, "request", return_value="granted") as req, \
                patch.object(permissions, "open_settings", return_value=True) as opn:
            self.assertTrue(setup_flow.do("perm.request:camera")["ok"])
            self.assertTrue(setup_flow.do("perm.settings:input")["ok"])
        req.assert_called_once_with("camera")
        opn.assert_called_once_with("input")

    # gestures, login
    def test_gestures_step_follows_the_gesture_setup_flag(self):
        import gesture_catalog as cat
        with patch.object(setup_flow, "_gesture_prefs", lambda: {"setup_done": True, "startup": "on"}):
            st = self.step("gestures")
            self.assertEqual(st["status"], "done")
            self.assertEqual(st["fields"][0]["value"], "on")
        self.assertEqual(self.step("gestures")["status"], "todo")
        with patch.object(cat, "set_pref") as sp:
            self.assertTrue(setup_flow.do("gestures.save", {"startup": "off"})["ok"])
        sp.assert_called_once_with("startup", "off")

    def test_login_item_step(self):
        agents = self.tmp / "LA"
        with patch.object(launchd, "agents_dir", lambda: agents), patch.object(os, "getuid", lambda: 501, create=True), Sys():
            self.assertEqual(self.step("login")["status"], "todo")
            self.assertTrue(setup_flow.do("login.enable")["ok"])
            self.assertEqual(self.step("login")["status"], "done")
            self.assertTrue(setup_flow.do("login.disable")["ok"])
            self.assertEqual(self.step("login")["status"], "todo")

    # google
    def test_google_credentials_are_validated_before_they_are_kept(self):
        good = {"installed": {"client_id": "x.apps.googleusercontent.com", "client_secret": "s", "redirect_uris": ["http://localhost"]}}
        self.assertTrue(setup_flow.install_google_credentials(json.dumps(good))[0])
        self.assertTrue((self.tmp / "gmail_credentials.json").is_file())
        (self.tmp / "gmail_credentials.json").unlink()
        for bad, word in (("{nope", "right kind"), (json.dumps({"web": good["installed"]}), "website"),
                          (json.dumps({"installed": {"client_id": "x"}}), "missing"), (json.dumps([1]), "isn't a Google"),
                          (json.dumps({"hello": 1}), "isn't a Google")):
            ok, msg = setup_flow.install_google_credentials(bad)
            self.assertFalse(ok)
            self.assertIn(word, msg)
        self.assertFalse((self.tmp / "gmail_credentials.json").exists())

    def test_google_file_chooser_and_connect_buttons(self):
        good = {"installed": {"client_id": "x", "client_secret": "s"}}
        src = self.tmp / "from_omri.json"
        src.write_text(json.dumps(good), encoding="utf-8")
        with Sys(run={"osascript": (0, str(src) + "\n", "")}):
            self.assertTrue(setup_flow.do("google.import_file")["ok"])
        with Sys(run={"osascript": (1, "", "User canceled. (-128)")}):
            self.assertFalse(setup_flow.do("google.import_file")["ok"])
        self.assertEqual(self.step("google")["items"][0]["status"], "done")
        fake_g, fake_c = MagicMock(), MagicMock()
        fake_g.authorize.return_value, fake_c.authorize.return_value = True, False
        with patch.dict(sys.modules, {"gmail_recap": fake_g, "gcalendar": fake_c}):
            setup_flow.do("google.gmail")
            setup_flow.wait_for_jobs()
            setup_flow.do("google.calendar")
            setup_flow.wait_for_jobs()
        jobs = setup_flow.state()["jobs"]
        self.assertTrue(jobs["google_gmail"]["ok"])
        self.assertFalse(jobs["google_calendar"]["ok"])
        self.assertIn("didn't connect", jobs["google_calendar"]["message"])

    def test_connecting_without_the_file_says_what_to_do_first(self):
        r = setup_flow.do("google.gmail")
        self.assertFalse(r["ok"])
        self.assertIn("file first", r["message"])

    def test_google_status_follows_the_token_files(self):
        for n in ("gmail_credentials.json", "gmail_token.json", "calendar_token.json"):
            (self.tmp / n).write_text("{}", encoding="utf-8")
        self.assertEqual(self.step("google")["status"], "done")

    # extras
    def test_optional_keys_save_and_remove_but_the_brain_key_is_not_handled_here(self):
        self.assertTrue(setup_flow.do("extras.save", {"name": "TAVILY_API_KEY", "value": "tvly-" + "x" * 30})["ok"])
        keys = {k["name"]: k for k in self.step("extras")["keys"]}
        self.assertTrue(keys["TAVILY_API_KEY"]["set"])
        self.assertNotIn("x" * 30, json.dumps(setup_flow.state()))
        self.assertNotIn("GROQ_API_KEY", keys)
        self.assertFalse(setup_flow.do("extras.save", {"name": "GROQ_API_KEY", "value": GOOD_KEY})["ok"])
        self.assertFalse(setup_flow.do("extras.save", {"name": "PATH", "value": "x" * 30})["ok"])
        self.assertTrue(setup_flow.do("extras.remove", {"name": "TAVILY_API_KEY"})["ok"])
        self.assertFalse({k["name"]: k for k in self.step("extras")["keys"]}["TAVILY_API_KEY"]["set"])

    # skipping and finishing
    def test_required_steps_cannot_be_skipped_the_others_can(self):
        for sid in ("you", "account", "brain", "welcome", "finish", "nonsense"):
            self.assertFalse(setup_flow.skip(sid)["ok"], sid)
        self.assertTrue(setup_flow.skip("google")["ok"])
        self.assertEqual(self.step("google")["status"], "skipped")
        setup_flow.unskip("google")
        self.assertEqual(self.step("google")["status"], "todo")

    def test_finishing_is_refused_until_the_required_steps_are_done(self):
        r = setup_flow.do("finish.complete")
        self.assertFalse(r["ok"])
        self.assertIn("About you", r["message"])
        self.assertEqual(r["goto"], "you")
        self.assertTrue(setup_flow.needs_setup())

    def test_finishing_starts_g_i_l_and_stays_finished(self):
        hook = MagicMock()
        setup_flow.on_complete(hook)
        setup_flow.do("you.save", {"name": "Dad"})
        self.make_account()
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.assertEqual(setup_flow.state()["missing"], [])
        self.assertTrue(setup_flow.do("finish.complete")["ok"])
        hook.assert_called_once_with()
        self.assertFalse(setup_flow.needs_setup())
        self.assertTrue(json.loads((self.tmp / "mac_setup.json").read_text())["complete"])
        secrets.remove("GROQ_API_KEY")                                     # a required piece goes missing later…
        self.assertTrue(setup_flow.needs_setup())                          # …and the guide comes back for it

    def test_a_broken_hook_does_not_stop_the_finish(self):
        setup_flow.on_complete(MagicMock(side_effect=RuntimeError("x")))
        setup_flow.do("you.save", {"name": "Dad"})
        self.make_account()
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.assertTrue(setup_flow.do("finish.complete")["ok"])

    def test_unknown_and_failing_buttons_never_raise(self):
        self.assertFalse(setup_flow.do("nope.nope")["ok"])
        self.assertFalse(setup_flow.do(None)["ok"])
        with patch.object(setup_flow, "save_profile", side_effect=RuntimeError("boom")):
            r = setup_flow.do("you.save", {"name": "Dad"})
        self.assertFalse(r["ok"])
        self.assertIn("RuntimeError", r["message"])

    def test_a_step_that_cannot_be_read_does_not_break_the_page(self):
        with patch.dict(setup_flow._BUILDERS, {"login": MagicMock(side_effect=RuntimeError("x"))}):
            st = self.step("login")
        self.assertEqual(st["status"], "fail")
        self.assertEqual(len(setup_flow.state()["steps"]), 12)

    def test_progress_survives_a_damaged_file(self):
        (self.tmp / "mac_setup.json").write_text("{nope", encoding="utf-8")
        self.assertTrue(setup_flow.needs_setup())
        self.assertTrue(setup_flow.do("welcome.start")["ok"])

    def test_the_finish_report_is_the_self_check_report(self):
        r = setup_flow.do("finish.report")
        self.assertIn("self-check report", r["report"])
        self.assertNotIn(GOOD_KEY, r["report"])

    def test_the_state_never_contains_a_secret(self):
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.make_account("Dad", "correct horse 42")
        blob = json.dumps(setup_flow.state()) + setup_flow.do("finish.report")["report"]
        self.assertNotIn(GOOD_KEY, blob)
        self.assertNotIn("correct horse 42", blob)


class TestSetupInTheSelfCheck(_Data):
    def test_the_setup_appears_in_the_check_page_and_the_report(self):
        res = {r.id: r for r in checks.run_all()}
        for sid in ("setup_you", "setup_account", "setup_face", "setup_brain", "setup_voice", "setup_login", "setup_google"):
            self.assertIn(sid, res)
        self.assertEqual(res["setup_brain"].status, "todo")           # required → "to do"
        self.assertEqual(res["setup_google"].status, "warn")          # optional → just a heads-up
        self.assertIn("Setup guide", res["setup_brain"].fix)
        for kind in ("microphone", "input", "automation"):
            self.assertIn(kind, res)
        secrets.set("GROQ_API_KEY", GOOD_KEY)
        self.assertEqual({r.id: r for r in checks.run_all()}["setup_brain"].status, "ok")
        self.assertIn("Your setup", checks.report_text())

    def test_the_page_and_the_api_are_served(self):
        self.assertEqual(setup_flow.pages(), {"/setup": setup_flow.PAGE})
        self.assertTrue(setup_flow.PAGE.is_file())
        self.assertEqual(sorted(setup_flow.api()), ["mac_send_report", "setup_do", "setup_goto", "setup_skip", "setup_state"])
        from mac import backend
        be = backend.MacBackend()
        self.assertIn("setup_state", be.hub_api())
        self.assertIn("mac_state", be.hub_api())                       # the self-check API is still there
        self.assertIn("/setup", be.hub_pages())
        self.assertIn("/check", be.hub_pages())

    def test_the_page_only_calls_methods_that_exist(self):
        html = setup_flow.PAGE.read_text(encoding="utf-8")
        import re
        called = set(re.findall(r'rpc\("([a-z_]+)"', html))
        self.assertTrue(called)
        self.assertTrue(called <= set(setup_flow.api()), called - set(setup_flow.api()))
        # every button id the page can send is one the server knows
        ids = set()
        for s in setup_flow.state()["steps"]:
            ids |= {a["id"] for a in (s.get("actions") or []) + (s.get("extra_actions") or [])}
            for it in s.get("perm_items") or []:
                ids |= {b["id"].split(":")[0] for b in it["buttons"]}
        for sid in sorted(ids):
            base = sid.split(":")[0]
            self.assertTrue(sid in setup_flow._ACTIONS or base in setup_flow._ARG_ACTIONS or sid.startswith("gestures."), sid)

    def test_the_page_builds_text_with_textcontent_never_innerhtml(self):
        html = setup_flow.PAGE.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", html)                             # nothing from a log or a name can inject script


# ── signing in and starting G.I.L. ────────────────────────────────────────────

class TestSignIn(_Data):
    def setUp(self):
        super().setUp()
        self.notes = []
        self.sess = session_mod.Session(notifier=lambda t, m: self.notes.append((t, m)))
        self.make_account("Dad")

    def test_a_recent_session_signs_in_without_asking(self):
        self.auth.save_session("Dad")
        with patch.object(self.auth, "run_web_login") as page:
            self.assertEqual(self.sess.sign_in(), "Dad")
        page.assert_not_called()

    def test_a_known_face_signs_in(self):
        fake = MagicMock()
        fake.scan_for_user.return_value = "Dad"
        with patch.object(session_mod.Session, "_face_ready", staticmethod(lambda: True)), patch.dict(sys.modules, {"face_login": fake}), \
                patch.object(self.auth, "run_web_login") as page:
            self.assertEqual(self.sess.sign_in(), "Dad")
        page.assert_not_called()
        self.assertEqual(self.auth.get_saved_session(), "Dad")

    def test_an_unknown_face_falls_through_to_the_password_page(self):
        fake = MagicMock()
        fake.scan_for_user.return_value = None
        with patch.object(session_mod.Session, "_face_ready", staticmethod(lambda: True)), patch.dict(sys.modules, {"face_login": fake}), \
                patch.object(self.auth, "run_web_login", return_value="Dad") as page:
            self.assertEqual(self.sess.sign_in(), "Dad")
        page.assert_called_once()

    def test_no_enrolled_face_means_the_camera_is_never_opened(self):
        fake = MagicMock()
        with patch.dict(sys.modules, {"face_login": fake}), patch.object(self.auth, "run_web_login", return_value="Dad"):
            self.assertEqual(self.sess.sign_in(), "Dad")
        fake.scan_for_user.assert_not_called()

    def test_a_cancelled_password_page_is_not_a_sign_in(self):
        with patch.object(self.auth, "run_web_login", return_value=None):
            self.assertIsNone(self.sess.sign_in())

    def test_when_the_page_cannot_be_shown_a_plain_macos_box_asks(self):
        asked = []

        def osa(cmd):
            asked.append(cmd[-1])
            return (0, "correct horse 42\n", "")
        with patch.object(self.auth, "run_web_login", return_value=False), Sys(run={"osascript": osa}):
            self.assertEqual(self.sess.sign_in(), "Dad")
        self.assertIn("hidden answer", asked[0])                       # the password is not shown while typing
        self.assertNotIn("correct horse", asked[0])

    def test_the_box_gives_three_tries_then_stops_and_cancel_ends_it(self):
        n = []
        with Sys(run={"osascript": lambda cmd: n.append(1) or (0, "wrong\n", "")}):
            self.assertIsNone(session_mod.Session.password_dialog())
        self.assertEqual(len(n), 3)
        with Sys(run={"osascript": (1, "", "User canceled.")}):
            self.assertIsNone(session_mod.Session.password_dialog())

    def test_no_account_means_no_box(self):
        with patch.object(accounts, "usernames", lambda: []), Sys() as s:
            self.assertIsNone(session_mod.Session.password_dialog())
        self.assertEqual(s.calls, [])

    def test_the_login_never_falls_back_to_a_tk_window_on_a_mac(self):
        with patch("gilplat.IS_MAC", True), patch.object(self.auth, "run_web_login", return_value=False), \
                patch.object(self.auth, "LoginWindow") as tk:
            self.assertIsNone(self.auth.run_login())
        tk.assert_not_called()

    def test_begin_failures_are_reported_not_raised(self):
        with patch.object(session_mod.Session, "sign_in", return_value=None):
            self.assertFalse(self.sess.begin())
        self.assertEqual(self.sess.state, session_mod.SIGNED_OUT)
        self.assertIn("Sign in", self.notes[-1][1])
        self.assertEqual(self.sess.title(), "◈ !")
        self.assertIn("Not signed in", self.sess.line())
        with patch.object(session_mod.Session, "sign_in", side_effect=RuntimeError("x")):
            self.assertFalse(self.sess.begin())
        self.assertEqual(self.sess.state, session_mod.FAILED)
        with patch.object(session_mod.Session, "sign_in", return_value="Dad"), \
                patch.object(session_mod.Session, "_start_services", side_effect=ImportError("pyobjc")):
            self.assertFalse(self.sess.begin())
        self.assertEqual(self.sess.state, session_mod.FAILED)
        self.assertIn("ImportError", self.sess.error)
        self.assertIn("self-check", self.notes[-1][1])
        self.assertIn("Needs attention", self.sess.line())

    def test_begin_success_sets_the_user_and_runs(self):
        with patch.object(session_mod.Session, "sign_in", return_value="Dad"), \
                patch.object(session_mod.Session, "_start_services") as go:
            self.assertTrue(self.sess.begin())
        go.assert_called_once_with("Dad")
        self.assertEqual((self.sess.state, self.sess.username, os.environ["GIL_USER"]), (session_mod.RUNNING, "Dad", "Dad"))

    def test_start_runs_in_the_background_and_not_twice(self):
        gate = threading.Event()
        with patch.object(session_mod.Session, "begin", lambda s: gate.wait(2)):
            self.assertTrue(self.sess.start())
            self.assertFalse(self.sess.start())
            gate.set()

    def test_starting_services_builds_the_window_then_the_engine_then_the_voice_loop(self):
        order = []
        engine = MagicMock()
        engine.start.side_effect = lambda: order.append("engine.start")
        fake_mod = SimpleNamespace(ConversationEngine=lambda username, window: order.append(("engine", username)) or engine)
        with patch.dict(sys.modules, {"conversation_engine": fake_mod}), \
                patch.object(session_mod.Session, "_init_history", staticmethod(lambda: order.append("history"))), \
                patch.object(session_mod.Session, "_start_engines", staticmethod(lambda: order.append("engines"))), \
                patch.object(session_mod.Session, "_wire", lambda *a: order.append("wire")), \
                patch.object(session_mod.Session, "_schedule_update_check", staticmethod(lambda w: order.append("updates"))):
            self.sess._start_services("Dad")
            self.assertTrue(wait_for(lambda: "engine.start" in order))
        self.assertEqual(order[:3], ["history", "engines", ("engine", "Dad")])
        self.assertIn("wire", order)
        self.assertIsInstance(self.sess.window, shell.MacWindow)
        self.assertEqual(self.sess.window.username, "Dad")
        self.sess.window._do_quit()

    def test_one_service_failing_does_not_stop_the_others(self):
        ran = []
        self.sess._guard("a", MagicMock(side_effect=RuntimeError("x")))
        self.sess._guard("b", lambda: ran.append("b"))
        self.assertEqual(ran, ["b"])

    def test_the_chat_is_not_opened_when_the_mac_started_us_at_login(self):
        sess = session_mod.Session(open_chat_at_start=False)
        engine = MagicMock()
        fake_mod = SimpleNamespace(ConversationEngine=lambda username, window: engine)
        with patch.dict(sys.modules, {"conversation_engine": fake_mod}), \
                patch.object(session_mod.Session, "_init_history"), patch.object(session_mod.Session, "_start_engines"), \
                patch.object(session_mod.Session, "_wire"), patch.object(session_mod.Session, "_schedule_update_check"), \
                patch.object(shell.MacWindow, "show_window") as show:
            sess._start_services("Dad")
            time.sleep(0.8)
        show.assert_not_called()
        sess.window._do_quit()

    def test_menu_actions_without_a_window_say_no(self):
        self.assertFalse(self.sess.open_chat())
        self.assertFalse(self.sess.wake())
        self.assertEqual(self.sess.title(), "◈ …")

    def test_menu_actions_with_a_window(self):
        self.sess.window = MagicMock()
        self.sess.state = session_mod.RUNNING
        self.assertTrue(self.sess.open_chat())
        self.assertTrue(self.sess.wake())
        self.sess.window.show_window.assert_called_once()
        self.sess.window.activate.assert_called_once()
        self.sess.window.title.return_value, self.sess.window.line.return_value = "◈ ♪", "Speaking"
        self.assertEqual((self.sess.title(), self.sess.line()), ("◈ ♪", "Speaking"))

    def test_updates_manual_check_says_both_answers(self):
        fake = SimpleNamespace(fetch_latest_release=lambda: None)
        with patch.dict(sys.modules, {"updater": fake}):
            self.assertIn("up to date", self.sess.check_updates())
        fake.fetch_latest_release = lambda: {"version": "9.9.9"}
        self.sess.window = MagicMock()
        with patch.dict(sys.modules, {"updater": fake}):
            self.assertIn("9.9.9", self.sess.check_updates())
        self.sess.window.show_update_toast.assert_called_once()
        fake.fetch_latest_release = MagicMock(side_effect=OSError)
        with patch.dict(sys.modules, {"updater": fake}):
            self.assertIn("couldn't reach", self.sess.check_updates())

    def test_voice_toggle_uses_the_voice_switch(self):
        state = {"on": True}
        fake = SimpleNamespace(voice_enabled=lambda: state["on"], set_voice_enabled=lambda on: state.update(on=on))
        with patch.dict(sys.modules, {"voice": fake}):
            self.assertIn("silent", self.sess.toggle_voice())
            self.assertFalse(state["on"])
            self.assertIn("on", self.sess.toggle_voice())

    def test_shutdown_saves_once_and_only_when_running(self):
        fake = MagicMock()
        hist = MagicMock()
        self.sess.username, self.sess.state = "Dad", session_mod.RUNNING
        with patch.dict(sys.modules, {"session_manager": fake, "chat_history": hist}):
            self.sess.shutdown()
            self.sess.shutdown()
        fake.trigger_shutdown.assert_called_once_with("Dad")
        hist.end_session.assert_called_once()
        other = session_mod.Session()
        fake2 = MagicMock()
        with patch.dict(sys.modules, {"session_manager": fake2}):
            other.shutdown()
        fake2.trigger_shutdown.assert_not_called()


# ── the window the rest of G.I.L. talks to ────────────────────────────────────

class TestMacWindow(unittest.TestCase):
    def setUp(self):
        self.opened, self.notes, self.quit = [], [], []
        self.win = shell.MacWindow("Dad", opener=lambda t: self.opened.append(t) or True,
                                   notifier=lambda t, m: self.notes.append((t, m)), quit_fn=lambda: self.quit.append(1))

    def tearDown(self):
        self.win._do_quit()

    def test_after_runs_things_in_order_on_one_thread_even_with_delays(self):
        out, threads = [], set()
        for i, ms in enumerate((600, 0, 300)):                     # (far apart: a slow computer must not reorder them)
            self.win.after(ms, lambda i=i: (out.append(i), threads.add(threading.current_thread().name)))
        self.assertTrue(wait_for(lambda: len(out) == 3, seconds=10))
        self.assertEqual(out, [1, 2, 0])
        self.assertEqual(threads, {"GIL-Ui"})
        self.win.after(0, lambda a, b: out.append(a + b), 1, 2)
        self.assertTrue(wait_for(lambda: out[-1] == 3))
        self.assertIsNone(self.win.after(10))                       # Tk's bare `after(ms)` sleep is a no-op here
        self.win.after_idle(lambda: out.append("idle"))
        self.assertTrue(wait_for(lambda: out[-1] == "idle"))

    def test_a_failing_callback_does_not_stop_the_ones_after_it(self):
        out = []
        self.win.after(0, lambda: 1 / 0)
        self.win.after(0, lambda: out.append("ok"))
        self.assertTrue(wait_for(lambda: out == ["ok"]))

    def test_state_drives_the_menu_bar_words(self):
        heard = []
        self.win.on_state(heard.append)
        self.assertEqual((self.win.title(), self.win.line()), ("◈", "Ready"))
        self.win.set_state("speaking", said="hello")
        self.assertEqual((self.win.title(), self.win.line(), self.win.last_said), ("◈ ♪", "Speaking", "hello"))
        self.win.set_state("processing", heard="x")
        self.assertEqual(self.win.line(), "Processing")              # an unknown state still reads well
        self.assertEqual(heard, ["speaking", "processing"])

    def test_messages_go_to_the_history_when_the_chat_is_closed(self):
        saved = []
        fake = SimpleNamespace(save_message=lambda who, text: saved.append((who, text)))
        with patch.dict(sys.modules, {"chat_history": fake}):
            self.win.add_chat_message("hi", "gil")
            self.assertTrue(wait_for(lambda: saved))
        self.assertEqual(saved, [("gil", "hi")])

    def test_messages_go_to_the_chat_when_it_is_open_and_vigil_hears_them_too(self):
        chat = MagicMock()
        chat.winfo_exists.return_value = True
        self.win._chat_win = chat
        events = []
        self.win.gil_event = lambda *a: events.append(a)
        self.win.add_chat_message("hello", "gil")
        self.assertTrue(wait_for(lambda: chat.add_message.called))
        chat.add_message.assert_called_once_with("hello", "gil")
        self.assertEqual(events, [("message", "hello", "gil")])

    def test_anything_else_the_chat_offers_is_forwarded_and_missing_things_stay_missing(self):
        chat = SimpleNamespace(request_approval=lambda x: "yes", winfo_exists=lambda: True, nothing_callable=5)
        self.win._chat_win = chat
        self.assertEqual(self.win.request_approval("go?"), "yes")
        self.assertFalse(hasattr(self.win, "nothing_callable"))
        self.assertFalse(hasattr(self.win, "totally_unknown"))
        self.assertFalse(hasattr(self.win, "_private_thing"))
        self.win._chat_win = None
        self.assertFalse(hasattr(self.win, "request_approval"))

    def test_the_chat_opens_only_once_the_engine_has_given_it_a_way_to_send(self):
        self.win._open_chat_window()                                 # no send function yet: nothing happens
        self.assertIsNone(self.win._chat_win)
        made = []

        class FakeChat:
            def __init__(self, owner):
                made.append(owner)

            def winfo_exists(self):
                return True

            def show(self):
                made.append("show")

            def session_named(self, *a):
                pass
        self.win._chat_send_fn = lambda text: None
        with patch.dict(sys.modules, {"chat_web": SimpleNamespace(WebChat=FakeChat),
                                      "chat_history": SimpleNamespace(set_session_name_callback=lambda f: None)}):
            self.win.show_window()
            self.win.show_window()
        self.assertEqual(made, [self.win, "show"])                  # the second call raises the existing chat

    def test_the_wake_button_runs_the_engines_callback_off_the_menu_thread(self):
        out = []
        self.win.register_activate_callback(lambda: out.append(threading.current_thread().name))
        self.win.activate()
        self.assertTrue(wait_for(lambda: out))
        self.assertEqual(out, ["GIL-ManualActivate"])

    def test_updates_and_settings_and_unsupported_windows(self):
        self.win.show_update_toast({"version": "9.9", "notes": "faster"})
        self.assertTrue(wait_for(lambda: self.notes))
        self.assertIn("9.9", self.notes[0][1])
        self.win.open_settings()
        self.assertEqual(self.opened, ["/setup"])
        saved = []
        with patch.dict(sys.modules, {"chat_history": SimpleNamespace(save_message=lambda w, t: saved.append(t))}):
            self.win.show_3d("cube")
            self.assertTrue(wait_for(lambda: any("isn't available" in t for t in saved)))
            self.win.after(0, lambda: None)
        self.win.hide_3d(); self.win.refresh_tasks(); self.win.show_proactive_suggestion("x"); self.win._create_floating_chat_button()

    def test_quitting_closes_the_loop_once(self):
        threading.Timer(0.05, self.win.close).start()
        self.win.mainloop()                                          # returns when closed
        self.assertEqual(self.quit, [1])


if __name__ == "__main__":
    unittest.main()
