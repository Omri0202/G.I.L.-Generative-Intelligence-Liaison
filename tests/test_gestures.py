"""
Tests for the gesture feature: the catalog (fixed gestures, link parsing,
bindings + prefs storage), gesture_links (browser profiles, safe opening),
gesture_service (on/off, setup mode, the startup question), the voice/text
commands, and the local hub's request checks.

No camera, GUI or network: the camera process, the watcher and the browser are
all faked, and every file the code writes goes to a temp folder.
"""
import sys, os, json, shutil, tempfile, time, threading, http.client
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import unittest
from unittest.mock import MagicMock, patch

import gesture_catalog as cat
import gesture_links as links
import gesture_service as svc_mod

_REAL_CANNOT_RUN = svc_mod._cannot_run          # most tests below replace it with a stub

# These test how the WINDOWS code opens browsers and names the signed-in account. On a Mac the same calls go to
# mac/links.py, which tests/test_mac_core.py and tests/test_mac_integration.py cover.
WINDOWS_ONLY = unittest.skipIf(sys.platform == "darwin", "tests the Windows implementation")


class _TempPrefs(unittest.TestCase):
    """Point the catalog at a throwaway folder so the real prefs are never touched."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gil_gest_test_"))
        self._p = [
            patch.object(cat, "PREFS_FILE", self.tmp / "gesture_prefs.json"),
            patch.object(cat, "LEGACY_FILE", self.tmp / "gesture_config.json"),
        ]
        for p in self._p:
            p.start()
        cat._cache["key"] = None

    def tearDown(self):
        for p in self._p:
            p.stop()
        cat._cache["key"] = None
        shutil.rmtree(self.tmp, ignore_errors=True)


# ── catalog: reading what the user typed ──────────────────────────────────────

class TestParseTarget(unittest.TestCase):

    def test_https_link(self):
        r = cat.parse_target("https://mail.google.com/mail/u/0/#inbox")
        self.assertEqual(r["type"], "open_url")
        self.assertEqual(r["label"], "Gmail")

    def test_bare_domain_gets_https(self):
        r = cat.parse_target("github.com/anthropics")
        self.assertEqual(r["type"], "open_url")
        self.assertEqual(r["target"], "https://github.com/anthropics")

    def test_app_protocol_is_an_app(self):
        r = cat.parse_target("whatsapp://")
        self.assertEqual(r["type"], "open_app")
        self.assertEqual(r["label"], "Whatsapp")

    def test_plain_name_is_an_app(self):
        r = cat.parse_target("spotify")
        self.assertEqual(r["type"], "open_app")
        self.assertEqual(r["target"], "spotify")

    def test_windows_path_is_an_app(self):
        r = cat.parse_target(r"C:\Program Files\Foo\foo.exe")
        self.assertEqual(r["type"], "open_app")
        self.assertEqual(r["label"], "foo")

    def test_code_running_schemes_refused(self):
        for bad in ("javascript:alert(1)", "data:text/html,<b>x</b>", "file:///C:/x.exe",
                    "vbscript:msgbox", "ms-msdt:/id", "search-ms:query=x"):
            with self.assertRaises(cat.BindingError, msg=bad):
                cat.parse_target(bad)

    def test_shell_metacharacters_refused(self):
        for bad in ("notepad & calc", "calc | notepad", "calc > x", 'a"b', "x%PATH%",
                    "calc;calc", "calc^x"):
            with self.assertRaises(cat.BindingError, msg=bad):
                cat.parse_target(bad)

    def test_app_link_with_spaces_or_metachars_refused(self):
        with self.assertRaises(cat.BindingError):
            cat.parse_target("whatsapp:// & calc")

    def test_empty_and_huge_and_control_chars(self):
        for bad in ("", "   ", "x" * 700, "https://a.com/\x07"):
            with self.assertRaises(cat.BindingError):
                cat.parse_target(bad)

    def test_url_with_spaces_refused(self):
        with self.assertRaises(cat.BindingError):
            cat.parse_target("https://a.com/some thing")

    def test_url_without_host_refused(self):
        with self.assertRaises(cat.BindingError):
            cat.parse_target("https://")

    def test_is_google(self):
        self.assertTrue(cat.is_google("https://mail.google.com/"))
        self.assertTrue(cat.is_google("https://www.youtube.com/watch?v=1"))
        self.assertFalse(cat.is_google("https://notgoogle.com/"))
        self.assertFalse(cat.is_google("https://google.com.evil.io/"))

    def test_site_label_falls_back_to_host(self):
        self.assertEqual(cat.site_label("https://www.example.org/x"), "Example")
        self.assertEqual(cat.site_label("https://docs.google.com/d/1"), "Google Docs")


class TestCleanBinding(unittest.TestCase):

    def test_builtin_gets_its_real_label(self):
        b = cat.clean_binding({"type": "builtin", "action": "play_pause", "label": "x" * 99})
        self.assertEqual(b, {"type": "builtin", "action": "play_pause", "label": "Play / pause"})

    def test_unknown_builtin_refused(self):
        with self.assertRaises(cat.BindingError):
            cat.clean_binding({"type": "builtin", "action": "format_c"})

    def test_none(self):
        self.assertEqual(cat.clean_binding({"type": "none"})["type"], "none")

    def test_link_is_validated_and_label_trimmed(self):
        b = cat.clean_binding({"type": "open_url", "target": "https://claude.ai/", "label": "  " + "L" * 80,
                               "signed_in": True})
        self.assertEqual(b["target"], "https://claude.ai/")
        self.assertEqual(len(b["label"]), 40)
        self.assertIs(b["signed_in"], True)

    def test_open_url_rejects_an_app_target(self):
        with self.assertRaises(cat.BindingError):
            cat.clean_binding({"type": "open_url", "target": "spotify"})

    def test_garbage_refused(self):
        for bad in (None, "x", [], {"type": "weird"}, {}):
            with self.assertRaises(cat.BindingError):
                cat.clean_binding(bad)


# ── catalog: storage ──────────────────────────────────────────────────────────

class TestStorage(_TempPrefs):

    def test_defaults_when_nothing_saved(self):
        s = cat.load()
        self.assertEqual(s["prefs"]["startup"], "ask")
        self.assertFalse(s["prefs"]["setup_done"])
        self.assertEqual(set(s["bindings"]), set(cat.GESTURE_IDS))

    def test_every_default_binding_is_valid(self):
        for gid, b in cat.DEFAULT_BINDINGS.items():
            self.assertIn(gid, cat.GESTURE_IDS)
            self.assertEqual(cat.clean_binding(b), b)

    def test_set_binding_round_trip(self):
        cat.set_binding("peace", {"type": "open_url", "target": "https://github.com/"})
        self.assertEqual(cat.bindings()["peace"]["target"], "https://github.com/")
        # untouched gestures keep their defaults
        self.assertEqual(cat.bindings()["fist"]["action"], "mute_toggle")
        data = json.loads(cat.PREFS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(data["bindings"]["peace"]["type"], "open_url")

    def test_unknown_gesture_refused(self):
        with self.assertRaises(cat.BindingError):
            cat.set_binding("hadouken", {"type": "none"})

    def test_hand_edited_bad_binding_falls_back_to_default(self):
        cat.PREFS_FILE.write_text(json.dumps({"bindings": {
            "fist": {"type": "open_url", "target": "javascript:alert(1)"},
            "peace": {"type": "none"}}}), encoding="utf-8")
        b = cat.bindings()
        self.assertEqual(b["fist"]["action"], "mute_toggle")
        self.assertEqual(b["peace"]["type"], "none")

    def test_corrupt_file_gives_defaults(self):
        cat.PREFS_FILE.write_text("{nope", encoding="utf-8")
        self.assertEqual(cat.prefs()["hold"], "normal")

    def test_pref_validation(self):
        for key, bad in (("hold", "ludicrous"), ("startup", "sometimes"), ("nope", 1),
                         ("badge_pos", "1,2,3"), ("profile", "..\\x")):
            with self.assertRaises(cat.BindingError, msg=key):
                cat.set_pref(key, bad)
        cat.set_pref("hold", "careful")
        cat.set_pref("badge_pos", "-20,300")
        cat.set_pref("setup_done", 1)
        p = cat.prefs()
        self.assertEqual((p["hold"], p["badge_pos"], p["setup_done"]), ("careful", "-20,300", True))
        self.assertAlmostEqual(cat.hold_scale(), 1.6)

    def test_reset_bindings_keeps_prefs(self):
        cat.set_pref("hold", "quick")
        cat.set_binding("fist", {"type": "none"})
        cat.reset_bindings()
        self.assertEqual(cat.bindings()["fist"]["action"], "mute_toggle")
        self.assertEqual(cat.prefs()["hold"], "quick")

    def test_load_returns_a_copy(self):
        cat.load()["bindings"]["fist"]["action"] = "hacked"
        self.assertEqual(cat.bindings()["fist"]["action"], "mute_toggle")

    def test_legacy_file_seeds_bindings_without_being_modified(self):
        legacy = {"gestures": {
            "thumbs_up": {"type": "open_url", "target": "https://mail.google.com/", "label": "Gm"},
            "fist": {"type": "builtin", "action": "lock_screen"},
            "peace": {"type": "open_url", "target": "javascript:1"},      # unusable → default
            "not_a_gesture": {"type": "builtin", "action": "volume_up"},
        }}
        cat.LEGACY_FILE.write_text(json.dumps(legacy), encoding="utf-8")
        before = cat.LEGACY_FILE.read_text(encoding="utf-8")
        b = cat.bindings()
        self.assertEqual(b["thumbs_up"]["target"], "https://mail.google.com/")
        self.assertEqual(b["thumbs_up"]["label"], "Gmail")                # the cut-off label is rebuilt
        self.assertEqual(b["fist"]["action"], "lock_screen")
        self.assertEqual(b["peace"]["action"], "screenshot")
        self.assertNotIn("not_a_gesture", b)
        self.assertEqual(cat.LEGACY_FILE.read_text(encoding="utf-8"), before)
        self.assertFalse(cat.PREFS_FILE.exists())                         # reading never writes

    def test_first_save_carries_the_old_choices_over_and_the_old_file_stops_mattering(self):
        cat.LEGACY_FILE.write_text(json.dumps({"gestures": {
            "fist": {"type": "builtin", "action": "lock_screen"}}}), encoding="utf-8")
        cat.set_binding("peace", {"type": "none"})
        self.assertEqual(cat.bindings()["fist"]["action"], "lock_screen")     # kept, not reset
        cat.LEGACY_FILE.write_text(json.dumps({"gestures": {
            "fist": {"type": "builtin", "action": "volume_up"}}}), encoding="utf-8")
        self.assertEqual(cat.bindings()["fist"]["action"], "lock_screen")     # the new file is the truth now


# ── gesture_links ─────────────────────────────────────────────────────────────

class TestLinks(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gil_links_test_"))
        ud = self.tmp / "Google" / "Chrome" / "User Data"
        ud.mkdir(parents=True)
        (ud / "Local State").write_text(json.dumps({"profile": {
            "last_used": "Profile 2",
            "info_cache": {
                "Default":   {"name": "Person 1", "user_name": ""},
                "Profile 2": {"name": "Omri", "gaia_name": "Omri K", "user_name": "omri@example.com"},
                "Profile 5": {"name": "Work", "user_name": "work@example.com"},
            }}}), encoding="utf-8")
        self._env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @WINDOWS_ONLY
    def test_profiles_most_recent_first_with_accounts(self):
        ps = links._profiles("chrome")
        self.assertEqual([p["dir"] for p in ps], ["Profile 2", "Profile 5", "Default"])
        self.assertEqual(ps[0]["email"], "omri@example.com")
        self.assertEqual(ps[0]["name"], "Omri K")

    @WINDOWS_ONLY
    def test_describe_and_account(self):
        self.assertEqual(links.describe("chrome", "Profile 2"),
                         "Google Chrome · Omri K (omri@example.com)")
        self.assertEqual(links.google_account("chrome", "Profile 5"), "work@example.com")
        self.assertEqual(links.google_account("chrome", "Nope"), "")

    def test_no_local_state_means_no_profiles(self):
        self.assertEqual(links._profiles("edge"), [])
        self.assertEqual(links._profiles("firefox"), [])

    @WINDOWS_ONLY
    def test_open_url_uses_the_chosen_profile(self):
        with patch.object(links, "_find_exe", return_value=r"C:\x\chrome.exe"), \
             patch.object(links.subprocess, "Popen") as popen:
            ok, msg = links.open_url("https://mail.google.com/", "chrome", "Profile 2")
        self.assertTrue(ok)
        popen.assert_called_once()
        args = popen.call_args[0][0]
        self.assertEqual(args, [r"C:\x\chrome.exe", "--profile-directory=Profile 2",
                                "https://mail.google.com/"])
        self.assertIn("omri@example.com", msg)

    @WINDOWS_ONLY
    def test_unknown_profile_name_is_never_passed_through(self):
        with patch.object(links, "_find_exe", return_value=r"C:\x\chrome.exe"), \
             patch.object(links.subprocess, "Popen") as popen:
            links.open_url("https://a.com/", "chrome", 'Evil" --flag')
        self.assertEqual(popen.call_args[0][0], [r"C:\x\chrome.exe", "https://a.com/"])

    @WINDOWS_ONLY
    def test_firefox_gets_no_profile_flag(self):
        with patch.object(links, "_find_exe", return_value=r"C:\x\firefox.exe"), \
             patch.object(links.subprocess, "Popen") as popen:
            links.open_url("https://a.com/", "firefox", "Profile 2")
        self.assertEqual(popen.call_args[0][0], [r"C:\x\firefox.exe", "https://a.com/"])

    def test_not_a_web_link_is_refused_before_anything_starts(self):
        with patch.object(links.subprocess, "Popen") as popen, \
             patch.object(links.webbrowser, "open") as wb:
            for bad in ("file:///C:/x.exe", "javascript:1", "https://a.com/ x", 'https://a.com/"', ""):
                ok, _ = links.open_url(bad, "chrome", "")
                self.assertFalse(ok, bad)
        popen.assert_not_called()
        wb.assert_not_called()

    @WINDOWS_ONLY
    def test_falls_back_to_default_browser_when_the_exe_wont_start(self):
        with patch.object(links, "_find_exe", return_value=r"C:\x\chrome.exe"), \
             patch.object(links.subprocess, "Popen", side_effect=OSError("boom")), \
             patch.object(links.webbrowser, "open", return_value=True) as wb:
            ok, _ = links.open_url("https://a.com/", "chrome", "")
        self.assertTrue(ok)
        wb.assert_called_once_with("https://a.com/")

    @WINDOWS_ONLY
    def test_default_choice_uses_webbrowser(self):
        with patch.object(links.webbrowser, "open", return_value=True) as wb:
            ok, _ = links.open_url("https://a.com/", "default", "")
        self.assertTrue(ok)
        wb.assert_called_once()

    def test_open_binding_dispatch(self):
        with patch.object(links, "open_url", return_value=(True, "ok")) as ou, \
             patch.object(links, "open_app", return_value=(True, "ok")) as oa:
            links.open_binding({"type": "open_url", "target": "https://a.com/"},
                               {"browser": "chrome", "profile": "Profile 2"})
            ou.assert_called_once_with("https://a.com/", "chrome", "Profile 2")
            links.open_binding({"type": "open_app", "target": "spotify"}, {})
            oa.assert_called_once_with("spotify")
        self.assertFalse(links.open_binding({"type": "builtin"}, {})[0])

    def test_open_app_needs_a_target(self):
        self.assertFalse(links.open_app("  ")[0])


# ── gesture_service ───────────────────────────────────────────────────────────

class _FakeWatcher:
    def __init__(self, speak_fn=None, extra_actions=None):
        self.learning = False
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def snapshot(self):
        return {"fresh": True, "hand": True, "gesture": "fist", "target": "fist", "state": "scanning",
                "progress": 0.5, "need": 0.9, "moving": False,
                "mode": "command", "last": {"gesture": None, "text": "", "ts": 0.0}}

    def run_binding(self, gid):
        return True, f"ran {gid}"


class TestService(_TempPrefs):

    def setUp(self):
        super().setUp()
        self._patches = [
            patch.object(svc_mod, "_cannot_run", return_value=""),
            patch.object(svc_mod, "viewer_alive", return_value=False),
            patch.object(svc_mod, "read_status", return_value={}),
            patch.object(svc_mod.GestureService, "_supervise", lambda self: None),
            patch.object(svc_mod.GestureService, "_kill_headless", lambda self: None),
            patch.object(svc_mod, "STATUS_FILE", self.tmp / "status.json"),
            patch("gestures.GestureWatcher", _FakeWatcher),
        ]
        for p in self._patches:
            p.start()
        self.svc = svc_mod.GestureService()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        super().tearDown()

    def test_start_stop(self):
        self.assertFalse(self.svc.is_on())
        self.assertIn("on", self.svc.start())
        self.assertTrue(self.svc.is_on())
        self.assertIn("already on", self.svc.start())
        self.assertTrue(self.svc._watcher.running)
        w = self.svc._watcher
        self.assertIn("off", self.svc.stop())
        self.assertFalse(self.svc.is_on())
        self.assertFalse(w.running)
        self.assertIn("already off", self.svc.stop())

    @WINDOWS_ONLY
    def test_the_downloaded_app_says_plainly_that_gestures_are_not_in_it(self):
        with patch.object(svc_mod.sys, "frozen", True, create=True):
            msg = _REAL_CANNOT_RUN()
        self.assertIn("downloaded G.I.L. app", msg)
        self.assertNotIn("packaged", msg)                     # a word the people using the download won't know
        self.assertIn("Everything else works", msg)

    def test_open_hub_explains_instead_of_opening_a_setup_that_cannot_work(self):
        self.svc.window = MagicMock()
        with patch.object(svc_mod, "_cannot_run", return_value="No camera tools here."),              patch("gesture_hub.open_window") as opened:
            self.assertFalse(self.svc.open_hub(setup=True))
            self.assertEqual(self.svc.unavailable(), "No camera tools here.")
        opened.assert_not_called()
        self.svc.window.add_chat_message.assert_called_once_with("No camera tools here.", "gil")
        self.svc.window.after.assert_called_once_with(0, self.svc.window.show_window)   # brought forward, so it's seen

    def test_open_hub_opens_when_gestures_can_run(self):
        with patch("gesture_hub.open_window", return_value=True) as opened:
            self.assertTrue(self.svc.open_hub(setup=True))
        opened.assert_called_once_with(setup=True)

    def test_cannot_run_reports_why_and_stays_off(self):
        with patch.object(svc_mod, "_cannot_run", return_value="No camera tools here."):
            msg = self.svc.start()
        self.assertEqual(msg, "No camera tools here.")
        self.assertFalse(self.svc.is_on())
        self.assertIsNone(self.svc._watcher)

    def test_snapshot_phases(self):
        self.assertEqual(self.svc.snapshot()["phase"], "off")
        self.svc.start()
        s = self.svc.snapshot()
        self.assertEqual(s["phase"], "ready")
        self.assertEqual(s["gesture_name"], "Fist")
        self.assertEqual(s["action"], "Mute / unmute")          # the label of the bound action
        self.svc._error = "Camera is busy"
        s = self.svc.snapshot()
        self.assertEqual((s["phase"], s["message"]), ("error", "Camera is busy"))

    def test_camera_window_closing_ends_only_implicit_gestures(self):
        self.svc.start(implicit=True)
        self.svc.camera_window_closed()
        self.assertFalse(self.svc.is_on())
        self.svc.start()                                        # asked for by name
        self.svc.camera_window_closed()
        self.assertTrue(self.svc.is_on())

    def test_asking_by_name_upgrades_an_implicit_start(self):
        self.svc.start(implicit=True)
        self.svc.start()
        self.svc.camera_window_closed()
        self.assertTrue(self.svc.is_on())

    def test_setup_mode_pauses_actions_and_stops_if_it_started_the_camera(self):
        self.assertEqual(self.svc.begin_setup(), "ok")
        self.assertTrue(self.svc.is_on())
        self.assertTrue(self.svc._watcher.learning)
        self.assertTrue(self.svc.snapshot()["learning"])
        self.svc.end_setup(keep_on=False)
        self.assertFalse(self.svc.is_on())

    def test_setup_mode_leaves_gestures_on_when_they_were_already_on(self):
        self.svc.start()
        self.svc.begin_setup()
        self.svc.end_setup(keep_on=False)
        self.assertTrue(self.svc.is_on())
        self.assertFalse(self.svc._watcher.learning)

    def test_finishing_setup_can_keep_gestures_on(self):
        self.svc.begin_setup()
        self.svc.end_setup(keep_on=True)
        self.assertTrue(self.svc.is_on())
        self.svc.camera_window_closed()                         # no longer "implicit"
        self.assertTrue(self.svc.is_on())

    def test_abandoned_setup_expires(self):
        self.svc.begin_setup()
        self.svc._learn_until = time.time() - 1                 # the page stopped sending heartbeats
        self.svc._tick()
        self.assertFalse(self.svc.is_on())

    def test_heartbeat_extends_learning_only_while_learning(self):
        self.svc.start()
        self.svc.keep_learning()
        self.assertFalse(self.svc.snapshot()["learning"])
        self.svc.begin_setup()
        self.svc._learn_until = time.time() + 1
        self.svc.keep_learning()
        self.assertGreater(self.svc._learn_until, time.time() + 20)

    def test_test_button_runs_the_binding(self):
        self.assertEqual(self.svc.test("fist"), (True, "ran fist"))

    # the startup question

    def test_startup_off_does_nothing(self):
        cat.set_pref("startup", "off")
        with patch.object(self.svc, "_ask") as ask:
            self.svc.on_startup()
        self.assertFalse(self.svc.is_on())
        ask.assert_not_called()

    def test_startup_on_turns_gestures_on_and_says_so(self):
        cat.set_pref("startup", "on")
        self.svc.window = MagicMock()
        self.svc.on_startup()
        self.assertTrue(self.svc.is_on())
        self.svc.window.add_chat_message.assert_called()
        self.assertIn("badge", self.svc.window.add_chat_message.call_args[0][0])

    def test_startup_ask_runs_the_question_off_thread(self):
        started = threading.Event()
        with patch.object(self.svc, "_ask", side_effect=lambda: started.set()):
            self.svc.on_startup()
            self.assertTrue(started.wait(2))
        self.assertFalse(self.svc.is_on())

    def test_ask_sets_the_pending_flag_on_the_engine_and_the_badge(self):
        eng = MagicMock()
        eng._pending_gesture_ask = 0.0
        self.svc.attach(engine=eng, window=MagicMock())
        with patch.object(svc_mod, "has_camera", return_value=True), \
             patch.dict(sys.modules, {"voice": SimpleNamespace(is_speaking=lambda: False)}), \
             patch.object(self.svc, "_show_badge_ask") as badge:
            self.svc._ask()
        self.assertGreater(eng._pending_gesture_ask, time.time())
        self.assertTrue(self.svc.snapshot()["asking"])
        badge.assert_called_once()

    def test_ask_is_skipped_without_a_camera_or_when_already_on(self):
        eng = MagicMock()
        eng._pending_gesture_ask = 0.0
        self.svc.attach(engine=eng, window=MagicMock())
        with patch.object(svc_mod, "has_camera", return_value=False):
            self.svc._ask()
        self.assertEqual(eng._pending_gesture_ask, 0.0)

    def test_answer_yes_turns_on_and_opens_setup_the_first_time(self):
        with patch.object(self.svc, "open_hub") as hub, \
             patch.object(svc_mod.threading, "Timer") as timer:
            out = self.svc.answer_ask("yes")
            timer.return_value.start.assert_called_once()
            timer.call_args[0][1]()                              # what the timer would run
        self.assertTrue(self.svc.is_on())
        self.assertIn("badge", out)
        self.assertIn("choose what each gesture does", out)
        hub.assert_called_once_with(setup=True)
        self.assertEqual(cat.prefs()["startup"], "ask")

    def test_answer_yes_skips_setup_once_done(self):
        cat.set_pref("setup_done", True)
        with patch.object(svc_mod.threading, "Timer") as timer:
            out = self.svc.answer_ask("yes")
        timer.assert_not_called()
        self.assertNotIn("choose what each", out)

    def test_answer_always_remembers(self):
        cat.set_pref("setup_done", True)
        out = self.svc.answer_ask("always")
        self.assertEqual(cat.prefs()["startup"], "on")
        self.assertTrue(self.svc.is_on())
        self.assertIn("Always on", out)

    def test_answer_never_remembers_and_stays_off(self):
        out = self.svc.answer_ask("never")
        self.assertEqual(cat.prefs()["startup"], "off")
        self.assertFalse(self.svc.is_on())
        self.assertIn("won't ask again", out)

    def test_answer_no_changes_nothing(self):
        out = self.svc.answer_ask("no")
        self.assertEqual(cat.prefs()["startup"], "ask")
        self.assertFalse(self.svc.is_on())
        self.assertIn("ask again next time", out)

    def test_answering_clears_the_question(self):
        eng = MagicMock()
        eng._pending_gesture_ask = 1e12
        self.svc.attach(engine=eng, window=MagicMock())
        self.svc._ask_until = time.time() + 60
        self.svc.answer_ask("no")
        self.assertEqual(eng._pending_gesture_ask, 0.0)
        self.assertFalse(self.svc.snapshot()["asking"])


# ── what the user says ────────────────────────────────────────────────────────

class _SyncThread:
    def __init__(self, target=None, **kw):
        self._t = target

    def start(self):
        self._t()


class _NoTimer:
    created = []

    def __init__(self, delay, fn, *a, **k):
        _NoTimer.created.append((delay, fn))

    def start(self):
        pass


class TestCommands(_TempPrefs):

    def setUp(self):
        super().setUp()
        import fast_path_handler as fph
        self.fph = fph
        _NoTimer.created = []
        self._patch = patch.object(fph, "threading", SimpleNamespace(Thread=_SyncThread, Timer=_NoTimer))
        self._patch.start()
        self.svc = MagicMock()
        self.svc.is_on.return_value = False
        self.svc.start.return_value = "Gesture detection is on."
        self.svc.stop.return_value = "Gesture detection is off."
        self.svc.unavailable.return_value = ""
        self.eng = MagicMock()
        self.eng._last_spoke_at = [0.0]
        self.eng._last_said = [""]
        self.eng._pending_gesture_ask = 0.0
        self.eng._gesture_service.return_value = self.svc

    def tearDown(self):
        self._patch.stop()
        super().tearDown()

    def cmd(self, text):
        return self.fph._gestures_cmd(text, text.lower(), self.eng)

    def said(self):
        return " ".join(c[0][0] for c in self.eng.window.add_chat_message.call_args_list)

    def test_turn_on(self):
        for phrase in ("gil turn on gestures", "turn on gesture detection", "enable gestures",
                       "start gesture detection", "Please activate the gestures", "הדלק מחוות"):
            self.svc.reset_mock()
            self.svc.is_on.return_value = False
            self.assertTrue(self.cmd(phrase), phrase)
            self.svc.start.assert_called_once()

    def test_turn_on_says_where_the_badge_is_and_starts_setup_first_time(self):
        self.svc.is_on.side_effect = [False, True]
        self.svc.start.side_effect = lambda: "Gesture detection is on."
        # is_on() is checked after start(); make it flip
        self.svc.is_on.side_effect = None
        self.svc.is_on.return_value = True
        self.assertTrue(self.cmd("turn on gestures"))
        self.assertIn("badge", self.said())
        self.assertIn("choose what each gesture does", self.said())
        self.assertEqual(len(_NoTimer.created), 1)
        _NoTimer.created[0][1]()
        self.svc.open_hub.assert_called_once_with(setup=True)

    def test_turn_on_does_not_repeat_setup_once_done(self):
        cat.set_pref("setup_done", True)
        self.svc.is_on.return_value = True
        self.cmd("turn on gestures")
        self.assertEqual(_NoTimer.created, [])
        self.assertNotIn("choose what each", self.said())

    def test_turn_on_failure_is_reported(self):
        self.svc.is_on.return_value = False
        self.svc.start.return_value = "I can't open the camera."
        self.cmd("turn on gestures")
        self.assertIn("can't open the camera", self.said())

    def test_always_remembers_startup(self):
        self.svc.is_on.return_value = True
        self.assertTrue(self.cmd("always turn on gestures when you start"))
        self.assertEqual(cat.prefs()["startup"], "on")

    def test_turn_off(self):
        for phrase in ("turn off gestures", "stop gesture detection", "disable gestures", "כבה מחוות"):
            self.svc.stop.reset_mock()
            self.assertTrue(self.cmd(phrase), phrase)
            self.svc.stop.assert_called_once()

    def test_plain_on_forms_turn_gestures_on(self):
        # "gesture on" (no s, no verb) went to the AI, which just claimed "Gesture detection activated."
        for phrase in ("gesture on", "Gesture on.", "gestures on", "gesture mode on", "Gesture control on!",
                       "turn gesture mode on", "turn gesture detection on please", "put gestures on",
                       "activate gesture mode", "launch gestures", "gesture mode", "gestures",
                       "please gesture detection", "gil gesture mode now", "hand gestures on"):
            self.svc.reset_mock()
            self.svc.is_on.return_value = False
            self.assertTrue(self.cmd(phrase), phrase)
            self.svc.start.assert_called_once()
            self.svc.stop.assert_not_called()

    def test_plain_off_forms_turn_gestures_off(self):
        for phrase in ("gesture off", "gestures off.", "gesture mode off", "turn gesture mode off",
                       "gesture control off please", "put gestures off", "switch off the gesture mode"):
            self.svc.reset_mock()
            self.assertTrue(self.cmd(phrase), phrase)
            self.svc.stop.assert_called_once()
            self.svc.start.assert_not_called()

    def test_sentences_that_only_mention_gestures_are_not_commands(self):
        for phrase in ("show me the gestures on the screen", "the gesture on the left is wrong",
                       "the gesture off camera", "I like gestures", "gesture modes are cool",
                       "don't turn on gestures", "do not activate gesture mode", "never start gestures",
                       "please don't turn gestures off", "gesture on the table"):
            self.assertFalse(self.cmd(phrase), phrase)
        self.svc.start.assert_not_called()
        self.svc.stop.assert_not_called()

    def test_setup_and_settings_open_the_hub(self):
        self.assertTrue(self.cmd("gesture setup"))
        self.svc.open_hub.assert_called_with(setup=True)
        self.assertTrue(self.cmd("open gesture settings"))
        self.svc.open_hub.assert_called_with(setup=False)

    def test_setup_and_settings_explain_instead_of_opening_when_gestures_cannot_run(self):
        self.svc.unavailable.return_value = "Hand gestures aren't included in the downloaded G.I.L. app yet."
        for phrase in ("gesture setup", "open gesture settings", "set up my gestures"):
            self.assertTrue(self.cmd(phrase), phrase)
            self.assertIn("aren't included in the downloaded", self.said())
        self.svc.open_hub.assert_not_called()

    def test_status_question(self):
        self.svc.is_on.return_value = True
        self.assertTrue(self.cmd("are gestures on"))
        self.assertIn("Yes", self.said())
        self.svc.start.assert_not_called()
        self.svc.stop.assert_not_called()

    def test_never_ask(self):
        self.assertTrue(self.cmd("never ask me about gestures"))
        self.assertEqual(cat.prefs()["startup"], "off")

    def test_questions_and_coding_tasks_are_left_alone(self):
        for phrase in ("what is gesture recognition", "build a gesture recognition project",
                       "how do hand gestures work", "write code for gesture detection",
                       "explain gestures to me", "train a gesture classifier"):
            self.assertFalse(self.cmd(phrase), phrase)
        self.svc.start.assert_not_called()

    def test_unrelated_and_long_and_ambiguous_phrases_ignored(self):
        self.assertFalse(self.cmd("turn on the lights"))
        self.assertFalse(self.cmd("stop the music"))
        self.assertFalse(self.cmd("gestures " + "blah " * 15))
        self.assertFalse(self.cmd("start and stop gestures"))     # unclear → leave it to the brain
        self.assertFalse(self.cmd("I like gestures"))

    # the yes/no to the startup question

    def answer(self, text, pending=True):
        self.eng._pending_gesture_ask = time.time() + 60 if pending else 0.0
        return self.fph._gesture_ask_confirm(text, text.lower(), self.eng)

    def test_answers_map_to_choices(self):
        cases = {"yes": "yes", "yeah sure": "yes", "turn it on": "yes", "כן": "yes",
                 "always": "always", "always on": "always",
                 "no": "no", "not now": "no", "no thanks": "no", "maybe later": "no",
                 "never": "never", "never ask again": "never", "don't ask again": "never"}
        for said, choice in cases.items():
            self.svc.answer_ask.reset_mock()
            self.assertTrue(self.answer(said), said)
            self.svc.answer_ask.assert_called_once_with(choice)

    def test_more_ways_to_answer(self):
        cases = {"yes please": "yes", "sure, go ahead": "yes", "yeah turn them on": "yes",
                 "ok": "yes", "okay do it": "yes", "of course": "yes", "בטח": "yes", "כן בבקשה": "yes",
                 "always turn them on": "always", "yes always": "always", "תמיד": "always",
                 "nope": "no", "nah thanks": "no", "not today": "no", "no thank you": "no",
                 "לא": "no", "לא עכשיו": "no",
                 "stop asking": "never", "never ask me again": "never", "no need to ask": "never"}
        for said, choice in cases.items():
            self.assertEqual(self.fph.gesture_answer(said.lower()), choice, said)

    def test_ambient_speech_never_counts_as_an_answer(self):
        # "I'm going to go." was heard live and — through a bare "go" — turned the camera on.
        for said in ("I'm going to go.", "go", "please", "I'm not sure", "stop", "dont", "now",
                     "what's the weather in paris", "yes I think we should go to the shop",
                     "he said yes", "no yes", "not sure", "okay so anyway", "I'll go and see",
                     "turn on the lights", "let's go", "oh yes and then", "", "  ", "the on"):
            self.assertIsNone(self.fph.gesture_answer(said.lower()), said)
            self.svc.answer_ask.reset_mock()
            self.assertFalse(self.answer(said), said)
            self.svc.answer_ask.assert_not_called()

    def test_not_now_is_a_no_not_a_yes(self):
        self.assertEqual(self.fph.gesture_answer("not now"), "no")
        self.assertEqual(self.fph.gesture_answer("no not now"), "no")

    def test_engine_ignores_other_speech_only_when_the_gesture_question_is_all_it_waits_on(self):
        from conversation_engine import ConversationEngine as CE
        def eng(**kw):
            e = SimpleNamespace(_pending_gesture_ask=time.time() + 60, _auto_running=False,
                                _pending_fix=None, _agent_gate=None,
                                _pending_recap=[{}], _pending_recap_g=[{}])
            e.__dict__.update(kw)
            return e
        self.assertTrue(CE._only_gesture_ask_pending(eng()))
        self.assertFalse(CE._only_gesture_ask_pending(eng(_pending_gesture_ask=0.0)))
        self.assertFalse(CE._only_gesture_ask_pending(eng(_pending_fix={"x": 1})))
        self.assertFalse(CE._only_gesture_ask_pending(eng(_auto_running=True)))
        self.assertFalse(CE._only_gesture_ask_pending(eng(_pending_recap=[{"a": 1}])))

    def test_an_ordinary_yes_is_not_taken_when_nothing_was_asked(self):
        self.assertFalse(self.answer("yes", pending=False))
        self.svc.answer_ask.assert_not_called()

    def test_unrelated_reply_while_asked_falls_through(self):
        self.assertFalse(self.answer("what's the weather in paris"))
        self.svc.answer_ask.assert_not_called()

    def test_handlers_are_registered_before_the_autonomous_loop(self):
        names = [h.__name__ for h in self.fph._HANDLERS]
        self.assertIn("_gestures_cmd", names)
        self.assertLess(names.index("_gesture_ask_confirm"), names.index("_gestures_cmd"))
        if "_auto_control" in names:
            self.assertLess(names.index("_gestures_cmd"), names.index("_auto_control"))


# ── the local hub ─────────────────────────────────────────────────────────────

class TestHub(_TempPrefs):

    @classmethod
    def _call(cls, port, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hdrs = dict(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data:
            hdrs.setdefault("Content-Type", "application/json")
        c.request(method, path, body=data, headers=hdrs)
        r = c.getresponse()
        out = (r.status, r.read())
        c.close()
        return out

    def setUp(self):
        super().setUp()
        import gesture_hub
        self.hub = gesture_hub
        self.fake = MagicMock()
        self.fake.snapshot.return_value = {"on": False, "phase": "off"}
        self.fake.start.return_value = "on"
        self.fake.stop.return_value = "off"
        self.fake.begin_setup.return_value = "ok"
        self._p = [
            patch.object(gesture_hub, "PORTS", (0,)),
            patch.object(gesture_hub.gesture_service, "get", return_value=self.fake),
            patch.object(gesture_hub.gesture_links, "installed_browsers", return_value=[
                {"id": "chrome", "name": "Google Chrome", "default": True,
                 "profiles": [{"dir": "Profile 2", "name": "Omri", "email": "o@example.com"}]}]),
            # google_account()/describe() read the browser's own files — keep the real ones out of the test
            patch.object(gesture_hub.gesture_links, "_profiles", return_value=[
                {"dir": "Profile 2", "name": "Omri", "email": "o@example.com"}]),
        ]
        for p in self._p:
            p.start()
        self.port = gesture_hub.start_server()
        self.assertGreater(self.port, 0)

    def tearDown(self):
        self.hub.stop_server()
        for p in self._p:
            p.stop()
        super().tearDown()

    def api(self, method, *args, headers=None):
        h = {"X-GIL": "1"} if headers is None else headers
        st, body = self._call(self.port, "POST", "/api", {"method": method, "args": list(args)}, h)
        return st, (json.loads(body)["result"] if st == 200 else None)

    def test_a_second_server_cannot_share_the_port(self):
        # on Windows SO_REUSEADDR lets two processes listen on one port, so a second G.I.L.
        # could have the page talk to the first one's gestures
        with self.assertRaises(OSError):
            self.hub._Server(("127.0.0.1", self.port), self.hub._Handler)

    def test_page_is_served(self):
        st, body = self._call(self.port, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"<html", body.lower())
        self.assertEqual(self._call(self.port, "GET", "/nothing")[0], 404)

    def test_state_has_everything_the_page_needs(self):
        st, r = self.api("state")
        self.assertEqual(st, 200)
        self.assertEqual([g["id"] for g in r["gestures"]], cat.GESTURE_IDS)
        for key in ("fixed", "quick", "sites", "apps", "bindings", "prefs", "browsers", "live"):
            self.assertIn(key, r)
        self.assertTrue(all("hold" in g for g in r["gestures"]))
        self.assertEqual(r["account"], "")                     # no profile chosen yet

    def test_bind_and_parse(self):
        _, r = self.api("bind", "peace", {"type": "open_url", "target": "https://github.com/"})
        self.assertTrue(r["ok"])
        self.assertEqual(cat.bindings()["peace"]["target"], "https://github.com/")
        _, r = self.api("bind", "peace", {"type": "open_url", "target": "javascript:alert(1)"})
        self.assertFalse(r["ok"])
        self.assertEqual(cat.bindings()["peace"]["target"], "https://github.com/")
        _, r = self.api("parse", "https://mail.google.com/")
        self.assertTrue(r["ok"] and r["google"])
        _, r = self.api("parse", "whatsapp://")
        self.assertTrue(r["ok"] and not r["google"])
        _, r = self.api("parse", "")
        self.assertFalse(r["ok"])

    @WINDOWS_ONLY
    def test_set_browser_only_accepts_what_is_installed(self):
        _, r = self.api("set_browser", "chrome", "Profile 2")
        self.assertTrue(r["ok"])
        self.assertEqual(r["account"], "o@example.com")
        self.assertEqual((cat.prefs()["browser"], cat.prefs()["profile"]), ("chrome", "Profile 2"))
        self.assertFalse(self.api("set_browser", "netscape", "")[1]["ok"])
        self.assertFalse(self.api("set_browser", "chrome", "Profile 99")[1]["ok"])
        self.assertEqual(cat.prefs()["profile"], "Profile 2")

    @WINDOWS_ONLY
    def test_state_reports_the_signed_in_account(self):
        self.api("set_browser", "chrome", "Profile 2")
        self.assertEqual(self.api("state")[1]["account"], "o@example.com")

    def test_check_opens_through_the_chosen_profile(self):
        self.api("set_browser", "chrome", "Profile 2")
        with patch.object(self.hub.gesture_links, "open_url", return_value=(True, "Opened")) as ou:
            _, r = self.api("check", "https://mail.google.com/")
        self.assertTrue(r["ok"])
        ou.assert_called_once_with("https://mail.google.com/", "chrome", "Profile 2")

    def test_toggle_learn_beat_reset_pref(self):
        self.assertEqual(self.api("toggle", True)[1]["message"], "on")
        self.fake.start.assert_called_once()
        self.assertEqual(self.api("toggle", False)[1]["message"], "off")
        self.assertTrue(self.api("learn", True)[1]["ok"])
        self.api("learn", False, True)
        self.fake.end_setup.assert_called_once_with(True)
        self.api("beat")
        self.fake.keep_learning.assert_called_once()
        self.assertTrue(self.api("pref", "hold", "careful")[1]["ok"])
        self.assertFalse(self.api("pref", "hold", "x")[1]["ok"])
        self.api("bind", "fist", {"type": "none"})
        _, r = self.api("reset")
        self.assertEqual(r["bindings"]["fist"]["action"], "mute_toggle")

    def test_unknown_method_gives_null_not_a_crash(self):
        st, r = self.api("os.system", "calc")
        self.assertEqual((st, r), (200, None))

    def test_post_without_the_gil_header_is_refused(self):
        self.assertEqual(self.api("state", headers={})[0], 403)
        self.assertEqual(self.api("state", headers={"X-GIL": "0"})[0], 403)

    def test_a_foreign_host_header_is_refused(self):
        # DNS rebinding: a web page's own domain pointed at 127.0.0.1
        self.assertEqual(self.api("state", headers={"X-GIL": "1", "Host": "evil.example.com"})[0], 403)
        self.assertEqual(self._call(self.port, "GET", "/", headers={"Host": "evil.example.com"})[0], 403)
        self.assertEqual(self.api("state", headers={"X-GIL": "1", "X-Forwarded-For": "8.8.8.8"})[0], 403)
        self.assertEqual(self.api("state", headers={"X-GIL": "1", "Host": f"localhost:{self.port}"})[0], 200)

    def test_oversized_body_is_refused(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api", body=b"x", headers={"X-GIL": "1", "Content-Length": str(10_000_000)})
        try:
            r = c.getresponse()
            self.assertEqual(r.status, 413)
        except (ConnectionError, http.client.HTTPException):
            pass                                                # also fine: the connection was dropped
        finally:
            c.close()

    def test_wrong_path_for_post(self):
        st, _ = self._call(self.port, "POST", "/other", {}, {"X-GIL": "1"})
        self.assertEqual(st, 404)


# ── checking a gesture during setup: the recording plumbing ───────────────────

def _rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n", encoding="utf-8")


class TestRecording(_TempPrefs):

    def setUp(self):
        super().setUp()
        self._rp = [
            patch.object(svc_mod, "REC_CTL", self.tmp / "rec.json"),
            patch.object(svc_mod, "REC_OUT", self.tmp / "rec.jsonl"),
            patch.object(svc_mod, "_cannot_run", return_value=""),
            patch.object(svc_mod, "viewer_alive", return_value=True),
            patch.object(svc_mod, "read_status", return_value={}),
            patch.object(svc_mod.GestureService, "_supervise", lambda self: None),
            patch.object(svc_mod.GestureService, "_kill_headless", lambda self: None),
            patch.object(svc_mod, "STATUS_FILE", self.tmp / "status.json"),
            patch("gestures.GestureWatcher", _FakeWatcher),
        ]
        for p in self._rp:
            p.start()
        self.svc = svc_mod.GestureService()

    def tearDown(self):
        for p in self._rp:
            p.stop()
        super().tearDown()

    def test_summary_counts_frames_hands_and_what_each_hand_was_read_as(self):
        _rows(svc_mod.REC_OUT, [
            {"id": "fist:1", "t": 0, "label": "fist", "lm": [[0, 0, 0]]},
            {"id": "fist:1", "t": 1, "label": "pinch", "lm": [[0, 0, 0]]},
            {"id": "fist:1", "t": 2, "label": "fist", "lm": [[0, 0, 0]]},
            {"id": "fist:1", "t": 3, "label": None, "lm": [[0, 0, 0]]},     # a hand, but no gesture
            {"id": "fist:1", "t": 4, "label": None, "lm": None},            # no hand at all
            {"id": "peace:1", "t": 5, "label": "peace", "lm": [[0, 0, 0]]},  # a different try
        ])
        self.assertEqual(svc_mod.record_summary("fist:1"),
                         {"frames": 5, "hands": 4, "labels": {"fist": 2, "pinch": 1, "unknown": 1}})
        self.assertEqual(svc_mod.record_summary("fist:2"), {"frames": 0, "hands": 0, "labels": {}})

    def test_summary_with_no_file_is_empty_not_an_error(self):
        self.assertEqual(svc_mod.record_summary("fist:1"), {"frames": 0, "hands": 0, "labels": {}})

    def test_record_tells_the_camera_process_how_long_to_log(self):
        self.svc.start()
        before = time.time()
        self.assertTrue(self.svc.record("fist:1", 3))
        ctl = json.loads(svc_mod.REC_CTL.read_text(encoding="utf-8"))
        self.assertEqual(ctl["id"], "fist:1")
        self.assertAlmostEqual(ctl["until"] - before, 3, delta=1)
        self.assertTrue(self.svc.record("fist:2", 600))                 # never longer than a few seconds
        self.assertLess(json.loads(svc_mod.REC_CTL.read_text(encoding="utf-8"))["until"] - time.time(), 7)

    def test_record_refuses_when_nothing_could_be_recorded(self):
        self.assertFalse(self.svc.record("fist:1"))                     # gestures are off
        self.svc.start()
        for bad in ("", "fist", "fist:", "../x:1", "FIST:1", "fist:1234", "a" * 40 + ":1", None):
            self.assertFalse(self.svc.record(bad), bad)
        self.assertFalse(svc_mod.REC_CTL.exists())
        with patch.object(svc_mod, "viewer_alive", return_value=False):
            self.assertFalse(self.svc.record("fist:1"))                 # the camera process isn't up
        self.assertFalse(svc_mod.REC_CTL.exists())

    def test_reset_clears_both_files(self):
        self.svc.start()
        self.svc.record("fist:1")
        _rows(svc_mod.REC_OUT, [{"id": "fist:1", "t": 0, "label": "fist", "lm": [[0, 0, 0]]}])
        self.svc.record_reset()
        self.assertFalse(svc_mod.REC_CTL.exists() or svc_mod.REC_OUT.exists())
        self.svc.record_reset()                                         # and again is fine

    def test_every_pose_that_can_be_checked_is_something_the_camera_can_say(self):
        ids = [p["id"] for p in cat.CHECK_POSES]
        self.assertEqual(len(ids), len(set(ids)))
        for g in cat.GESTURES:
            if not g["id"].endswith(("_cursor", "_fist", "_thumbs", "_hands")):
                self.assertIn(g["id"], ids)                             # every setup gesture can be checked
        for p in cat.CHECK_POSES:
            self.assertTrue(p["name"] and p["icon"] and p["how"])
            self.assertTrue(svc_mod._REC_ID.match(p["id"] + ":1"), p["id"])


class TestRecordingApi(TestHub):

    def test_state_lists_the_poses(self):
        self.assertEqual([p["id"] for p in self.api("state")[1]["poses"]], [p["id"] for p in cat.CHECK_POSES])

    def test_record_and_result_over_the_api(self):
        self.fake.record.return_value = True
        self.assertEqual(self.api("record", "fist:1", 3)[1], {"ok": True, "error": ""})
        self.fake.record.assert_called_once_with("fist:1", 3.0)
        self.fake.record.return_value = False
        r = self.api("record", "fist:1", 3)[1]
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"])
        self.assertFalse(self.api("record", "fist:1", "soon")[1]["ok"])  # not a number of seconds
        with patch.object(self.hub.gesture_service, "record_summary",
                          return_value={"frames": 3, "hands": 2, "labels": {"fist": 2}}):
            r = self.api("record_result", "fist:1")[1]
        self.assertEqual((r["ok"], r["frames"], r["labels"]), (True, 3, {"fist": 2}))
        self.assertTrue(self.api("record_reset")[1]["ok"])
        self.fake.record_reset.assert_called_once()

    def test_recording_needs_the_same_header_as_everything_else(self):
        self.assertEqual(self.api("record", "fist:1", headers={})[0], 403)


# ── the classifier: what a hand shape is read as ──────────────────────────────

def _load_classifier():
    """The classifier lives in gesture_classify.py (pure maths, shared with the Mac camera worker);
    camera_viewer.py only re-exports it, because that script opens the camera when imported."""
    import gesture_classify
    return gesture_classify.classify_gesture


def _hand(fingers="....", thumb=(0.38, 0.66), scale=1.0, wrist=(0.5, 0.8), turn=0.0):
    """A flat hand drawn from the wrist up, wrist at `wrist`, palm 0.2 long at scale 1. `fingers` is index,
    middle, ring, pinky: 'U' for up, '.' for curled. `thumb` is the thumb tip in the same units."""
    knuckles = {"i": (0.45, 0.60), "m": (0.50, 0.60), "r": (0.55, 0.60), "p": (0.60, 0.62)}
    lm = [None] * 21
    lm[0] = wrist
    base = {"i": 5, "m": 9, "r": 13, "p": 17}
    for f, state in zip("imrp", fingers):
        x, y = knuckles[f]
        n = base[f]
        lm[n] = (x, y)
        lm[n + 1] = (x, y - 0.05)                                       # the middle joint
        lm[n + 2] = (x, y - 0.09 if state == "U" else y - 0.02)
        lm[n + 3] = (x, y - 0.14 if state == "U" else y + 0.0)          # the tip: up past the joint, or curled below it
    lm[1], lm[2], lm[3], lm[4] = (0.47, 0.76), (0.44, 0.72), ((0.44 + thumb[0]) / 2, (0.72 + thumb[1]) / 2), thumb
    import math
    c, sn = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    out = []
    for x, y in lm:
        dx, dy = (x - 0.5) * scale, (y - 0.8) * scale
        out.append(SimpleNamespace(x=wrist[0] + dx * c - dy * sn, y=wrist[1] + dx * sn + dy * c))   # turned about the wrist
    return out


class TestClassifier(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.read = staticmethod(_load_classifier())

    def name(self, **kw):
        return self.read(_hand(**kw))[0]

    def test_a_closed_hand_with_the_thumb_resting_on_the_fingers_is_a_fist(self):
        # the thumb tip ends up ~0.09 from the index tip — under the old raw 0.11 pinch limit,
        # which is how a small, loose fist used to read as "pinch"
        self.assertEqual(self.name(thumb=(0.38, 0.66)), "fist")
        self.assertEqual(self.name(thumb=(0.40, 0.64)), "fist")
        self.assertEqual(self.name(thumb=(0.40, 0.58)), "fist")         # thumb at knuckle height — still resting, not up

    def test_a_fist_is_a_fist_at_any_distance_from_the_camera(self):
        for scale in (0.5, 0.8, 1.0, 1.6, 2.2):
            self.assertEqual(self.name(thumb=(0.38, 0.66), scale=scale), "fist", scale)

    def test_the_fingertips_touching_is_a_pinch_at_any_distance(self):
        for scale in (0.5, 1.0, 2.0):
            self.assertEqual(self.name(fingers="....", thumb=(0.45, 0.61), scale=scale), "pinch", scale)
            self.assertEqual(self.name(fingers=".UUU", thumb=(0.45, 0.62), scale=scale), "pinch", scale)

    def test_thumbs_up_needs_the_thumb_to_stick_up_past_the_knuckles(self):
        self.assertEqual(self.name(thumb=(0.36, 0.38)), "thumbs_up")
        self.assertEqual(self.name(thumb=(0.36, 0.38), scale=0.6), "thumbs_up")
        self.assertEqual(self.name(thumb=(0.38, 0.57)), "fist")          # only just above the knuckles — still a resting thumb

    def test_thumbs_down(self):
        self.assertEqual(self.name(thumb=(0.38, 1.0)), "thumbs_down")
        self.assertEqual(self.name(thumb=(0.38, 1.0), scale=0.6), "thumbs_down")

    def test_the_other_shapes(self):
        far = (0.30, 0.66)                                              # thumb out to the side
        self.assertEqual(self.name(fingers="UUUU", thumb=far), "open_hand")
        self.assertEqual(self.name(fingers="U...", thumb=far), "index_point")
        self.assertEqual(self.name(fingers="UU..", thumb=far), "peace")
        self.assertEqual(self.name(fingers="UUU.", thumb=far), "three_up")
        self.assertEqual(self.name(fingers="U..U", thumb=far), "rock_on")
        self.assertEqual(self.name(fingers="...U", thumb=far), "call_me")

    def test_fingers_are_judged_along_the_hand_not_up_the_picture(self):
        # an upside-down fist (thumbs down) used to look like an open hand, because its
        # curled fingertips are "higher in the picture" than their middle joints
        for turn in (180, 150, 210):
            self.assertNotEqual(self.name(fingers="....", thumb=(0.38, 0.66), turn=turn), "open_hand", turn)
        self.assertEqual(self.name(fingers="....", thumb=(0.38, 1.0), turn=0), "thumbs_down")
        # …and a hand tilted over still shows the fingers it is holding up
        far = (0.30, 0.66)
        for turn in (-50, -25, 25, 50, 80):
            self.assertEqual(self.name(fingers="UUUU", thumb=far, turn=turn), "open_hand", turn)
            self.assertEqual(self.name(fingers="UU..", thumb=far, turn=turn), "peace", turn)
            self.assertEqual(self.name(fingers="...U", thumb=far, turn=turn), "call_me", turn)

    def test_a_resting_thumb_that_nearly_touches_the_index_is_still_a_fist(self):
        # measured on a real fist: thumb tip ~0.25 palms from the index tip
        self.assertEqual(self.name(thumb=(0.405, 0.615)), "fist")

    def test_every_pose_you_can_check_is_one_the_classifier_returns(self):
        got = {self.name(thumb=(0.38, 0.66)), self.name(thumb=(0.36, 0.38)), self.name(thumb=(0.38, 1.0)),
               self.name(fingers="....", thumb=(0.45, 0.61)), self.name(fingers="UUUU", thumb=(0.30, 0.66)),
               self.name(fingers="U...", thumb=(0.30, 0.66)), self.name(fingers="UU..", thumb=(0.30, 0.66)),
               self.name(fingers="UUU.", thumb=(0.30, 0.66)), self.name(fingers="U..U", thumb=(0.30, 0.66)),
               self.name(fingers="...U", thumb=(0.30, 0.66))}
        self.assertEqual(got, {p["id"] for p in cat.CHECK_POSES})


# ── scanning: a shape has to earn its action ──────────────────────────────────

import gesture_scan
import gestures

FPS = 15


def _hold(scan, t, secs, label, hand=True, pos=(0.5, 0.5), per_frame=None):
    """Feed `secs` of frames at 15 fps; returns the time afterwards."""
    for i in range(max(1, round(secs * FPS))):
        t += 1 / FPS
        scan.feed(t, label, hand=hand, pos=per_frame(i) if per_frame else pos)
    return t


class TestScan(unittest.TestCase):

    def setUp(self):
        self.s = gesture_scan.Scan()
        self.need = 0.9

    def test_a_gesture_runs_only_once_it_has_been_held_for_its_whole_scan_time(self):
        t = 0.0
        t = _hold(self.s, t, 0.5, "call_me")
        self.assertFalse(self.s.ready(t, self.need))
        self.assertLess(self.s.progress(t, self.need), 1.0)
        t = _hold(self.s, t, 1.0, "call_me")
        self.assertTrue(self.s.ready(t, self.need))

    def test_a_hand_that_just_appeared_gets_a_moment_to_settle(self):
        t = _hold(self.s, 0.0, 0.3, "fist")
        self.assertTrue(self.s.settling(t))
        self.assertEqual(self.s.held(t), 0.0)
        t = _hold(self.s, t, 0.5, "fist")
        self.assertFalse(self.s.settling(t))
        self.assertGreater(self.s.held(t), 0.0)

    def test_shapes_passed_through_on_the_way_never_run(self):
        # making "call me" from an open hand: open → fist → peace → call me
        t, ran = 0.0, []
        for label, secs in (("open_hand", 0.5), ("fist", 0.6), ("peace", 0.6), ("call_me", 1.6)):
            for _ in range(round(secs * FPS)):
                t += 1 / FPS
                self.s.feed(t, label)
                if self.s.ready(t, self.need):
                    ran.append(label)
                    self.s.fire(t)
        self.assertEqual(ran, ["call_me"])

    def test_a_flicker_is_not_a_change_but_a_real_change_is(self):
        t = _hold(self.s, 0.0, 1.0, "fist")
        since = self.s.since
        t = _hold(self.s, t, 0.1, "peace")                 # two frames of something else
        t = _hold(self.s, t, 0.2, "fist")
        self.assertEqual((self.s.label, self.s.since), ("fist", since))
        t = _hold(self.s, t, 0.4, "peace")                 # and now it stays different
        self.assertEqual(self.s.label, "peace")

    def test_a_travelling_hand_is_not_holding_a_shape(self):
        # swiping a pointing hand across the picture must not count as holding "point"
        sweep = lambda i: (0.2 + i * 0.03, 0.5)
        t = _hold(self.s, 0.0, 2.0, "index_point", per_frame=sweep)
        self.assertFalse(self.s.ready(t, 0.8))
        t = _hold(self.s, t, 1.2, "index_point", pos=(0.8, 0.5))        # then it stops
        self.assertTrue(self.s.ready(t, 0.8))

    def test_normal_drift_while_holding_is_fine(self):
        wobble = lambda i: (0.5 + 0.02 * ((i % 4) - 1.5), 0.5 + 0.02 * ((i % 3) - 1))
        t = _hold(self.s, 0.0, 1.6, "fist", per_frame=wobble)
        self.assertTrue(self.s.ready(t, self.need))

    def test_after_something_runs_everything_waits_a_beat(self):
        t = _hold(self.s, 0.0, 1.5, "fist")
        self.assertTrue(self.s.ready(t, self.need))
        self.s.fire(t)
        # the hand relaxes into another shape: it can't run until the pause is over AND it has been scanned
        t = _hold(self.s, t, 1.0, "peace")
        self.assertFalse(self.s.ready(t, self.need))
        self.assertTrue(self.s.locked(t))
        t = _hold(self.s, t, 1.6, "peace")
        self.assertTrue(self.s.ready(t, self.need))

    def test_the_same_gesture_does_not_run_again_while_you_keep_holding_it(self):
        t = _hold(self.s, 0.0, 1.5, "call_me")
        self.s.fire(t)
        t = _hold(self.s, t, 6.0, "call_me")
        self.assertFalse(self.s.ready(t, self.need))
        self.assertFalse(self.s.ready(t, self.need, repeat_every=None))

    def test_it_runs_again_once_the_hand_has_really_moved_on_or_left(self):
        t = _hold(self.s, 0.0, 1.5, "call_me")
        self.s.fire(t)
        t = _hold(self.s, t, 1.0, "open_hand")              # moved on
        t = _hold(self.s, t, 2.0, "call_me")
        self.assertTrue(self.s.ready(t, self.need))
        self.s.fire(t)
        t += 1.0                                            # hand leaves the picture…
        t = _hold(self.s, t, 2.0, "call_me")                # …and comes back with the same shape
        self.assertTrue(self.s.ready(t, self.need))

    def test_a_brief_wobble_to_another_shape_does_not_re_arm_the_one_that_ran(self):
        t = _hold(self.s, 0.0, 1.5, "call_me")
        self.s.fire(t)
        t = _hold(self.s, t, 0.3, "peace")                  # long enough to count as a change, but not to re-arm
        t = _hold(self.s, t, 3.0, "call_me")
        self.assertFalse(self.s.ready(t, self.need))

    def test_volume_keeps_going_while_the_thumb_stays_up(self):
        runs, t = 0, 0.0
        for _ in range(round(6 * FPS)):
            t += 1 / FPS
            self.s.feed(t, "thumbs_up")
            if self.s.ready(t, 0.8, repeat_every=0.9):
                runs += 1
                self.s.fire(t)
        self.assertGreaterEqual(runs, 4)
        self.assertLessEqual(runs, 6)

    def test_an_unrecognised_hand_never_runs_anything(self):
        t = _hold(self.s, 0.0, 3.0, None)
        self.assertFalse(self.s.ready(t, self.need))
        self.assertEqual(self.s.progress(t, self.need), 0.0)

    def test_the_pace_setting_scales_the_scan_time(self):
        quick, normal, careful = (gesture_scan.hold_seconds("fist", sc) for sc in (0.7, 1.0, 1.6))
        self.assertLess(quick, normal)
        self.assertLess(normal, careful)
        self.assertGreaterEqual(gesture_scan.hold_seconds("fist", 0.01), gesture_scan.MIN_SECONDS)
        for g in cat.GESTURE_IDS + ["index_point", "fist_fist", "thumbs_thumbs", "hands_hands"]:
            self.assertIn(g, gesture_scan.HOLD_SECONDS, g)

    def test_two_hand_gestures_are_found_by_their_pair(self):
        self.assertEqual(gesture_scan.combo_id("fist", "fist"), "fist_fist")
        self.assertEqual(gesture_scan.combo_id("open_hand", "open_hand"), "hands_hands")
        self.assertIsNone(gesture_scan.combo_id("fist", "peace"))
        self.assertIsNone(gesture_scan.combo_id("fist", None))
        for cid in gesture_scan.COMBOS.values():
            self.assertIn(cid, {f["id"] for f in cat.FIXED})


class _FakePy:
    def __init__(self):
        self.calls = []

    def position(self):
        return (960, 540)

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name,) + a)

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)


class _RunNow:
    def __init__(self, target=None, args=(), **kw):
        self._t, self._a = target, args

    def start(self):
        self._t(*self._a)


class TestWatcherScanning(_TempPrefs):
    """The watcher end to end, one frame at a time, with a fake mouse and a virtual clock."""

    def setUp(self):
        super().setUp()
        self._wp = [patch.object(gestures, "_config", {k: dict(v) for k, v in cat.DEFAULT_BINDINGS.items()}),
                    patch.object(gestures.threading, "Thread", _RunNow)]
        for p in self._wp:
            p.start()
        self.w = gestures.GestureWatcher()
        self.ran, self.said = [], []
        self.w._execute = lambda g: self.ran.append(g)
        self.w._execute_combo = lambda c: self.ran.append(c)
        self.w._say = lambda t: self.said.append(t)
        self.w._write_result = lambda t: None
        self.py = _FakePy()
        self.t, self.n = 1000.0, 0

    def tearDown(self):
        for p in self._wp:
            p.stop()
        super().tearDown()

    def show(self, secs, gesture, gesture2=None, x=0.5, y=0.5, hand=True, sweep=0.0):
        for i in range(max(1, round(secs * FPS))):
            self.t += 1 / FPS
            self.n += 1
            self.w._frame({"ts": float(self.n), "gesture": gesture, "gesture2": gesture2,
                           "x": x + sweep * i, "y": y, "hand": hand}, self.t, self.py)

    def test_a_gesture_runs_once_after_a_moment_of_scanning(self):
        self.show(0.5, "call_me")
        self.assertEqual(self.ran, [])                       # still scanning
        self.show(1.5, "call_me")
        self.assertEqual(self.ran, ["call_me"])
        self.show(5.0, "call_me")                            # keep holding: it does not run again
        self.assertEqual(self.ran, ["call_me"])

    def test_making_a_gesture_through_other_shapes_runs_only_the_one_you_meant(self):
        for g, secs in (("open_hand", 0.4), ("fist", 0.5), ("peace", 0.5), ("call_me", 1.6)):
            self.show(secs, g)
        self.assertEqual(self.ran, ["call_me"])

    def test_relaxing_your_hand_after_an_action_does_not_start_another(self):
        self.show(1.6, "peace")
        self.assertEqual(self.ran, ["peace"])
        for g in ("fist", "open_hand", "three_up", "fist"):
            self.show(0.5, g)
        self.assertEqual(self.ran, ["peace"])

    def snap(self):
        with patch.object(gestures.time, "time", return_value=self.t):
            return self.w.snapshot()

    def test_the_badge_is_told_what_is_scanned_and_what_it_will_do(self):
        self.show(0.2, "fist")
        self.assertEqual(self.snap()["state"], "settling")
        self.show(0.6, "fist")
        snap = self.snap()
        self.assertEqual((snap["target"], snap["state"]), ("fist", "scanning"))
        self.assertTrue(0 < snap["progress"] < 1)
        self.assertGreater(snap["need"], 0)
        self.show(1.0, "fist")
        self.assertEqual(self.snap()["state"], "done")
        self.assertEqual(self.snap()["progress"], 1.0)
        self.show(0.5, "peace")
        self.assertEqual(self.snap()["state"], "paused")         # the beat after something ran

    def test_a_gesture_set_to_do_nothing_neither_runs_nor_blocks_the_next(self):
        self.w._execute = lambda g: self.ran.append(g)
        with patch.object(gestures, "_config", {**gestures._config, "fist": {"type": "none"}}):
            self.show(2.0, "fist")
            self.assertEqual(self.ran, [])
            self.show(1.6, "peace")                          # no pause was started by the silent fist
        self.assertEqual(self.ran, ["peace"])

    def test_setup_only_watches(self):
        self.w.learning = True
        self.show(3.0, "fist")
        self.assertEqual(self.ran, [])
        self.assertEqual(self.snap()["progress"], 1.0)                # the page still sees it being held

    def test_volume_repeats_while_held(self):
        self.show(6.0, "thumbs_up")
        self.assertGreaterEqual(len(self.ran), 4)
        self.assertTrue(all(r == "thumbs_up" for r in self.ran))

    def test_two_fists_lock_the_screen_and_a_single_fist_does_not_run_meanwhile(self):
        self.show(2.5, "fist", gesture2="fist")
        self.assertEqual(self.ran, ["fist_fist"])

    def test_two_hands_that_are_not_a_pair_do_nothing(self):
        self.show(3.0, "fist", gesture2="peace")
        self.assertEqual(self.ran, [])

    # ── the pointer ──

    def enter_cursor(self):
        self.show(1.5, "index_point", x=0.5, y=0.4)
        self.assertEqual(self.w._mode, "cursor")

    def test_pointing_briefly_does_not_start_the_cursor(self):
        self.show(0.5, "index_point")
        self.show(2.0, "open_hand")
        self.assertEqual(self.w._mode, "command")
        self.assertEqual(self.py.count("moveTo"), 0)

    def test_a_hand_sweeping_past_in_a_pointing_shape_does_not_start_the_cursor(self):
        self.show(3.0, "index_point", x=0.15, sweep=0.015)
        self.assertEqual(self.w._mode, "command")

    def test_pointing_steadily_starts_the_cursor_and_says_so(self):
        self.enter_cursor()
        self.assertEqual(self.said, ["Cursor on."])
        self.assertEqual(self.w._last_fired["text"], "Cursor on")

    def test_the_pointer_only_follows_a_pointing_hand(self):
        self.enter_cursor()
        self.py.calls.clear()
        self.show(1.0, "index_point", x=0.55, y=0.45, sweep=0.01)
        moved = self.py.count("moveTo")
        self.assertGreater(moved, 5)
        self.py.calls.clear()
        self.show(2.0, "open_hand", x=0.2, sweep=0.02)       # a hand that is just moving about
        self.show(1.0, "peace", x=0.4)
        self.assertEqual(self.py.count("moveTo"), 0)
        self.assertEqual(self.py.count("click"), 0)

    def test_pinching_clicks_where_the_pointer_already_is(self):
        self.enter_cursor()
        self.show(0.4, "pinch")
        self.show(0.3, "index_point")
        self.assertEqual([c for c in self.py.calls if c[0] == "click"], [("click",)])

    def test_a_hand_closing_into_a_fist_does_not_click_on_the_way(self):
        self.enter_cursor()
        self.show(2.0, "open_hand")                          # the hand drops the pointing shape
        self.show(0.5, "pinch")                              # …and passes through "pinch" while closing
        self.show(0.3, "fist")
        self.assertEqual(self.py.count("click"), 0)
        self.assertEqual(self.py.count("mouseDown"), 0)

    def test_a_held_pinch_is_a_drag_and_letting_go_does_not_also_click(self):
        # holding the pinch presses the button; opening the fingers releases it — and that's all.
        # (It used to click once more where you let go, which un-selected the text you had just dragged over.)
        self.enter_cursor()
        self.show(1.5, "pinch")
        self.assertEqual(self.py.count("mouseDown"), 1)
        self.show(0.8, "index_point")
        self.assertEqual(self.py.count("mouseUp"), 1)
        self.assertEqual(self.py.count("click"), 0)
        self.show(0.5, "pinch")                              # and a quick pinch afterwards is a normal click again
        self.show(0.3, "index_point")
        self.assertEqual(self.py.count("click"), 1)

    def test_a_flicker_of_pinch_is_not_a_click(self):
        self.enter_cursor()
        for _ in range(4):
            self.show(0.07, "pinch")
            self.show(0.07, "index_point")
        self.assertEqual(self.py.count("click"), 0)

    def test_peace_right_clicks_once_per_peace(self):
        self.enter_cursor()
        self.show(4.0, "peace")
        self.assertEqual(self.py.count("rightClick"), 1)

    def test_a_fist_leaves_the_cursor_without_also_running_the_fist_command(self):
        self.enter_cursor()
        self.show(1.5, "fist")
        self.assertEqual(self.w._mode, "command")
        self.show(3.0, "fist")
        self.assertEqual(self.ran, [])                       # no mute on the way out
        self.assertIn("Cursor off.", self.said)

    def test_the_cursor_switches_itself_off_when_you_stop_pointing(self):
        self.enter_cursor()
        self.show(gestures.CURSOR_IDLE - 1, "open_hand")
        self.assertEqual(self.w._mode, "cursor")
        self.show(2.0, "open_hand")
        self.assertEqual(self.w._mode, "command")
        self.assertEqual(self.ran, [])

    def test_the_hand_leaving_the_picture_also_ends_it_in_the_end(self):
        self.enter_cursor()
        self.show(gestures.CURSOR_IDLE + 1, None, hand=False)
        self.assertEqual(self.w._mode, "command")


# ── a gesture that closes gesture mode ────────────────────────────────────────

class TestGesturesOffAction(_TempPrefs):

    def setUp(self):
        super().setUp()
        self.off = []
        self._wp = [patch.object(gestures, "_config", {k: dict(v) for k, v in cat.DEFAULT_BINDINGS.items()}),
                    patch.object(gestures.threading, "Thread", _RunNow),
                    patch.object(gestures.time, "sleep", lambda s: self.off.append(("slept", s)))]
        for p in self._wp:
            p.start()
        gestures._config["peace"] = {"type": "builtin", "action": "gestures_off", "label": "Turn gestures off"}
        self.said = []
        self.w = gestures.GestureWatcher(extra_actions={"gestures_off": lambda: self.off.append("off")})
        self.w._say = lambda t: self.said.append(t)
        self.w._write_result = lambda t: None
        self.py = _FakePy()

    def tearDown(self):
        for p in self._wp:
            p.stop()
        super().tearDown()

    def hold(self, gesture, secs):
        t = 2000.0
        for i in range(round(secs * FPS)):
            t += 1 / FPS
            self.w._frame({"ts": float(i + 1), "gesture": gesture, "gesture2": None,
                           "x": 0.5, "y": 0.5, "hand": True}, t, self.py)

    def test_it_is_one_of_the_choices_for_a_gesture(self):
        self.assertIn("gestures_off", cat.QUICK_BY_ID)
        self.assertEqual(cat.QUICK_BY_ID["gestures_off"]["label"], "Turn gestures off")
        b = cat.set_binding("rock_on", {"type": "builtin", "action": "gestures_off"})
        self.assertEqual((b["type"], b["action"], b["label"]), ("builtin", "gestures_off", "Turn gestures off"))
        self.assertEqual(cat.bindings()["rock_on"]["action"], "gestures_off")

    def test_holding_the_gesture_turns_gesture_mode_off_after_saying_so(self):
        self.hold("peace", 1.5)
        self.assertEqual(self.off, [("slept", gestures.GOODBYE_SECONDS), "off"])   # the badge gets a moment first
        self.assertIn("Turning gestures off.", self.said)

    def test_a_scan_that_isnt_finished_leaves_gestures_on(self):
        self.hold("peace", 0.5)
        self.assertEqual(self.off, [])

    def test_the_test_button_does_not_end_the_setup_you_are_in(self):
        cat.set_binding("peace", {"type": "builtin", "action": "gestures_off"})   # run_binding reads the saved choice
        with patch.object(self.w, "_screenshot", side_effect=AssertionError("ran some other action")):
            ok, msg = self.w.run_binding("peace")
        self.assertTrue(ok)
        self.assertEqual(self.off, [])
        self.assertIn("off", msg)

    def test_the_service_hands_the_watcher_a_way_to_stop_itself(self):
        with patch.object(svc_mod, "_cannot_run", return_value=""), \
             patch.object(svc_mod, "viewer_alive", return_value=False), \
             patch.object(svc_mod.GestureService, "_supervise", lambda self: None), \
             patch.object(svc_mod.GestureService, "_kill_headless", lambda self: None), \
             patch.object(svc_mod, "STATUS_FILE", self.tmp / "status.json"), \
             patch("gestures.GestureWatcher", _FakeWatcher):
            svc = svc_mod.GestureService()
            svc.start()
            self.assertTrue(svc.is_on())
            svc._extra_actions()["gestures_off"]()
            self.assertFalse(svc.is_on())


# ── the camera not opening "sometimes" ────────────────────────────────────────

_REAL_SUPERVISE = svc_mod.GestureService._supervise          # TestService swaps it out; keep the real one


class _FakeProc:
    def __init__(self, alive=True):
        self.alive, self.terminated, self.pid = alive, False, 4242

    def poll(self):
        return None if self.alive else 1

    def terminate(self):
        self.terminated, self.alive = True, False


class TestCameraSupervision(_TempPrefs):
    """The once-a-second supervisor that keeps the camera process running."""

    def setUp(self):
        super().setUp()
        self.launches = 0

        def fake_launch(svc):
            self.launches += 1
            svc._popen, svc._launched_at = _FakeProc(), time.time()
            svc._launches.append(svc._launched_at)

        self._patches = [
            patch.object(svc_mod, "_cannot_run", return_value=""),
            patch.object(svc_mod, "viewer_alive", return_value=False),
            patch.object(svc_mod, "read_status", return_value={}),
            patch.object(svc_mod.GestureService, "_supervise", lambda self: None),
            patch.object(svc_mod.GestureService, "_kill_headless", lambda self: setattr(self, "_popen", None)),
            patch.object(svc_mod.GestureService, "_launch_viewer", fake_launch),
            patch.object(svc_mod, "STATUS_FILE", self.tmp / "status.json"),
            patch("gestures.GestureWatcher", _FakeWatcher),
        ]
        for p in self._patches:
            p.start()
        self.svc = svc_mod.GestureService()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        super().tearDown()

    def test_a_tick_that_was_running_while_gestures_went_off_starts_no_camera(self):
        self.svc.start()
        self.svc._lock.acquire()                              # stop() is in the middle of shutting down
        t = threading.Thread(target=self.svc._tick)
        t.start()
        time.sleep(0.25)
        self.assertEqual(self.launches, 0)                    # the tick waits its turn…
        self.svc._on = False                                  # …and finds gestures off
        self.svc._lock.release()
        t.join(3)
        self.assertEqual(self.launches, 0)                    # no camera process left running with gestures "off"

    def test_nothing_is_launched_while_gestures_are_off(self):
        self.svc._tick()
        self.assertEqual(self.launches, 0)

    def test_the_first_tick_after_turning_on_starts_the_camera(self):
        self.svc.start()
        self.svc._tick()
        self.assertEqual(self.launches, 1)

    def test_a_camera_that_quit_at_once_is_tried_again_within_seconds_not_half_a_minute(self):
        self.svc.start()
        self.svc._popen, self.svc._launched_at = _FakeProc(alive=False), time.time() - 0.5
        self.svc._tick()
        self.assertEqual(self.launches, 0)                    # give the camera a moment first
        self.svc._launched_at = time.time() - (svc_mod.RETRY_DELAY + 0.5)
        self.svc._tick()
        self.assertEqual(self.launches, 1)                    # … and far sooner than START_GRACE

    def test_turning_on_again_right_after_off_does_not_wait_for_the_old_launch(self):
        self.svc.start()
        self.svc._tick()
        self.assertEqual(self.launches, 1)
        self.svc.stop()
        self.svc.start()
        self.svc._tick()
        self.assertEqual(self.launches, 2)                    # it used to sit idle until 25 s after the first one

    def test_a_camera_process_still_starting_is_left_alone(self):
        self.svc.start()
        self.svc._popen, self.svc._launched_at = _FakeProc(), time.time() - 5
        self.svc._tick()
        self.assertEqual(self.launches, 0)

    def test_a_camera_process_that_never_shows_a_picture_is_replaced(self):
        self.svc.start()
        stuck = _FakeProc()
        self.svc._popen, self.svc._launched_at = stuck, time.time() - (svc_mod.START_GRACE + 5)
        self.svc._tick()
        self.assertTrue(stuck.terminated)                     # it would otherwise keep the camera for good
        self.assertEqual(self.launches, 1)

    def test_after_too_many_quick_failures_it_backs_off_to_once_a_minute(self):
        self.svc.start()
        now = time.time()
        self.svc._launches[:] = [now - 5 - i for i in range(svc_mod.MAX_LAUNCHES)]
        self.svc._popen, self.svc._launched_at = _FakeProc(alive=False), now - 10
        self.svc._tick()
        self.assertEqual(self.launches, 0)
        self.assertIn("camera", self.svc._error.lower())
        self.svc._launched_at = now - 61
        self.svc._tick()
        self.assertEqual(self.launches, 1)

    def test_only_the_newest_supervisor_keeps_going(self):
        self.svc._on, self.svc._thread = True, object()       # a newer supervisor has taken over
        with patch.object(svc_mod.time, "sleep"), patch.object(self.svc, "_tick") as tick:
            _REAL_SUPERVISE(self.svc)
        tick.assert_not_called()

    def test_the_current_supervisor_ticks_until_gestures_go_off(self):
        sleeps = []

        def fake_sleep(s):
            sleeps.append(s)
            if len(sleeps) >= 3:
                self.svc._on = False

        self.svc._on, self.svc._thread = True, threading.current_thread()
        with patch.object(svc_mod.time, "sleep", fake_sleep), patch.object(self.svc, "_tick") as tick:
            _REAL_SUPERVISE(self.svc)
        self.assertEqual(tick.call_count, 2)


def _load_open_camera(cv2, sleeps, statuses):
    """camera_viewer.py opens the camera when imported, so lift out just _open_camera."""
    import ast
    src = (Path(__file__).resolve().parent.parent / "camera_viewer.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_open_camera")
    ns = {"cv2": cv2, "time": SimpleNamespace(sleep=sleeps.append), "_status": lambda *a: statuses.append(a)}
    exec(ast.get_source_segment(src, node), ns)
    return ns["_open_camera"]


class _FakeCv2:
    CAP_DSHOW = 700

    def __init__(self, free_after):
        self.calls, self.free_after = 0, free_after

    def VideoCapture(self, *args):
        self.calls += 1
        free = self.calls > self.free_after
        return SimpleNamespace(isOpened=lambda: free, release=lambda: None, args=args)


class TestOpenCamera(unittest.TestCase):

    def test_a_camera_that_is_busy_for_a_moment_is_opened_when_it_frees_up(self):
        cv2, sleeps, statuses = _FakeCv2(free_after=6), [], []   # 3 rounds of two tries fail, the 4th works
        cam = _load_open_camera(cv2, sleeps, statuses)()
        self.assertIsNotNone(cam)
        self.assertEqual(len(sleeps), 3)                         # it waited between rounds, not at the end
        self.assertEqual(statuses[0][:2], ("starting", "Waiting for the camera…"))

    def test_a_camera_that_never_frees_up_gives_up_after_a_few_seconds(self):
        cv2, sleeps, statuses = _FakeCv2(free_after=10 ** 6), [], []
        self.assertIsNone(_load_open_camera(cv2, sleeps, statuses)(tries=4, pause=0.5))
        self.assertEqual(sleeps, [0.5] * 4)

    def test_a_free_camera_opens_straight_away(self):
        cv2, sleeps, statuses = _FakeCv2(free_after=0), [], []
        self.assertIsNotNone(_load_open_camera(cv2, sleeps, statuses)())
        self.assertEqual((sleeps, statuses), ([], []))


# ── apps from the Microsoft Store (Spotify didn't open) ───────────────────────

@WINDOWS_ONLY
class TestStoreApps(unittest.TestCase):

    def setUp(self):
        import actions
        self.actions = actions
        actions._STORE_IDS.clear()

    WIN_APPS = r"C:\Program Files\WindowsApps\SpotifyAB.SpotifyMusic_1.311.0.0_x64__zpdnekdrzrea0\spotify_cli.exe"

    def test_a_store_app_is_started_by_its_app_id_not_its_package_folder(self):
        # the app index only finds spotify_cli.exe inside WindowsApps; os.startfile "succeeds" on it and nothing opens
        with patch.object(self.actions, "_find_app", return_value=self.WIN_APPS), \
             patch.object(self.actions, "_launch_store_app", return_value=True) as launch, \
             patch.object(self.actions.os, "startfile") as startfile:
            reply = self.actions.open_app("spotify")
        launch.assert_called_once_with("spotify")
        startfile.assert_not_called()
        self.assertEqual(reply, "Launched spotify.")

    def test_if_the_store_launch_fails_it_falls_back_to_the_website(self):
        with patch.object(self.actions, "_find_app", return_value=self.WIN_APPS), \
             patch.object(self.actions, "_launch_store_app", return_value=False), \
             patch.object(self.actions.os, "startfile") as startfile, \
             patch.object(self.actions.webbrowser, "open") as web:
            reply = self.actions.open_app("spotify")
        startfile.assert_not_called()
        web.assert_called_once()
        self.assertIn("browser", reply)

    def test_ordinary_apps_are_untouched(self):
        with patch.object(self.actions, "_find_app", return_value=r"C:\Windows\notepad.exe"), \
             patch.object(self.actions, "_launch_store_app") as launch, \
             patch.object(self.actions.os, "startfile") as startfile:
            self.actions.open_app("notepad")
        launch.assert_not_called()
        startfile.assert_called_once_with(r"C:\Windows\notepad.exe")

    def _run(self, stdout):
        return SimpleNamespace(stdout=stdout)

    def test_launching_by_app_id(self):
        with patch.object(self.actions.subprocess, "run",
                          return_value=self._run("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify\n")) as run, \
             patch.object(self.actions.subprocess, "Popen") as popen:
            self.assertTrue(self.actions._launch_store_app("spotify"))
            self.assertTrue(self.actions._launch_store_app("Spotify"))          # remembered — no second lookup
        self.assertEqual(run.call_count, 1)
        popen.assert_called_with(["explorer.exe", "shell:AppsFolder\\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"],
                                 creationflags=self.actions.subprocess.CREATE_NO_WINDOW)

    def test_nothing_odd_reaches_powershell_or_explorer(self):
        with patch.object(self.actions.subprocess, "run") as run, patch.object(self.actions.subprocess, "Popen") as popen:
            self.assertFalse(self.actions._launch_store_app("a"))               # too short to be a name
            self.assertFalse(self.actions._launch_store_app(""))
            run.return_value = self._run("x; calc.exe\n")                      # not an app id
            self.assertFalse(self.actions._launch_store_app("spotify"))
            run.return_value = self._run("")                                   # no such app
            self.assertFalse(self.actions._launch_store_app("nonexistent app"))
        popen.assert_not_called()
        # shell characters in the requested name are dropped before they are put in the PowerShell line
        with patch.object(self.actions.subprocess, "run", return_value=self._run("")) as run:
            self.actions._launch_store_app("spo'; Remove-Item x; '")
        line = run.call_args[0][0][-1]
        self.assertNotIn(";", line.split("Where-Object")[1].split("|")[0].replace("-or", ""))
        self.assertNotIn("Remove-Item x;", line)


if __name__ == "__main__":
    unittest.main()
