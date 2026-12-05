"""
The one-click problem report, and the changes that came with it after the first real person tried the Mac app:

  * the report: what goes in, what is blanked out, where it is saved, what the person is told, who it is emailed to;
  * the permissions: the questions that make macOS LIST the app in Settings even when a pyobjc wrapper is missing,
    “Show GIL in Finder”, “Start over for this one”, and wording that no longer sends the person round in a circle;
  * the camera: it is only called “on” once pictures arrive, and the camera question is asked from the app itself.

macOS is faked (tests/macfakes.py); nothing here touches a real Mac, a real clipboard or the real home folder.
"""
import json, os, sys, shutil, tempfile, threading, time, unittest, urllib.error, urllib.request
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gesture_service as svc_mod
from mac import app as mac_app, backend as mac_backend, camera_worker as cw, checks, helper, paths, permissions, report, setup_flow
from tests.macfakes import FakeAV, FakeAppServices, FakeQuartz, Sys

ROOT = Path(__file__).resolve().parent.parent
KEY = "gsk_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


class _Home(unittest.TestCase):
    """A scratch support folder and log folder, and a stand-in for the person's home folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gil_report_test_"))
        self.data, self.logs, self.home = self.tmp / "data", self.tmp / "logs", self.tmp / "home"
        for d in (self.data, self.logs, self.home):
            d.mkdir()
        self.env = patch.dict(os.environ, {"GIL_DATA_DIR": str(self.data), "GIL_LOG_DIR": str(self.logs)})
        self.env.start()
        os.environ.pop("GIL_HELPER_EMAIL", None)
        self.files = cw.Files(self.tmp / "tmpfiles")
        self.files.base.mkdir()
        self.patches = [patch.object(paths, "home", lambda: self.home)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


def _results():
    """A small, fixed self-check, so the report tests don't run the real checks of the machine they are on."""
    return [checks.Result("camera", "Permissions", "Camera", checks.TODO, "Not asked yet for “GIL”.", "Click “Ask for access”.")]


class TestWhatGoesIntoTheReport(_Home):
    def build(self, note="", **kw):
        with patch.object(report, "setup_progress", lambda: "Your name: done\nYour face: todo"), \
             patch.object(report, "camera_state", lambda files=None: "camera process status (never written): (none)"):
            return report.build(note, results=_results(), **kw)

    def test_it_has_every_part_somebody_needs_to_find_the_problem(self):
        (self.logs / "gil.log").write_text("line one\nthe app log line\n", encoding="utf-8")
        (self.logs / "camera.log").write_text("[G.I.L. CAMERA] started\n", encoding="utf-8")
        (self.data / "mac_setup.json").write_text("{}", encoding="utf-8")
        text = self.build("The camera never starts")
        for needle in ("problem report", "What the person says went wrong", "The camera never starts", "self-check report",
                       "Camera: Not asked yet", "== Setup progress ==", "Your face: todo", "== The camera ==",
                       "== Files G.I.L. has made (names only) ==", "mac_setup.json", "== Anything about a crash ==",
                       "the app log line", "[G.I.L. CAMERA] started"):
            self.assertIn(needle, text)

    def test_nothing_secret_leaves_the_computer(self):
        (self.logs / "gil.log").write_text(
            f"key {KEY}\npassword: hunter2hunter2\nmail someone@example.com\nfile {self.home}/Library/GIL/x\n"
            f"also /Users/someoneelse/Desktop/a.txt\n", encoding="utf-8")
        text = self.build("my address is me@example.org")
        self.assertNotIn(KEY, text)
        self.assertNotIn("hunter2hunter2", text)
        self.assertNotIn("someone@example.com", text)
        self.assertNotIn("me@example.org", text)
        self.assertNotIn("someoneelse", text)
        self.assertNotIn(str(self.home), text)
        self.assertIn("/Users/(you)/Desktop/a.txt", text)

    def test_what_is_in_a_folder_is_named_but_never_shown(self):
        (self.data / "faces").mkdir()
        (self.data / "faces" / "face_embeddings.json").write_text('{"vec": [0.123456789]}', encoding="utf-8")
        (self.data / "secrets.json").write_text('{"GROQ_API_KEY": "' + KEY + '"}', encoding="utf-8")
        listing = report.files_made(self.data)
        self.assertIn("secrets.json", listing)
        self.assertIn("faces/face_embeddings.json", listing)
        self.assertNotIn("0.123456789", listing)
        self.assertNotIn(KEY, listing)

    def test_a_crash_is_included_from_the_apps_note_and_from_macos(self):
        (self.logs / "crash.txt").write_text("Traceback (most recent call last):\nValueError: boom\n", encoding="utf-8")
        diag = self.tmp / "DiagnosticReports"
        diag.mkdir()
        (diag / "GIL-2026-12-04-101010.ips").write_text('{"exception": {"type": "EXC_BAD_ACCESS"}}', encoding="utf-8")
        (diag / "Safari-2026-12-04.ips").write_text("not ours", encoding="utf-8")
        old = diag / "GIL-2020-01-01-000000.ips"
        old.write_text("ancient", encoding="utf-8")
        os.utime(old, (time.time() - 90 * 86400,) * 2)
        text = report.crash_text(diag)
        self.assertIn("ValueError: boom", text)
        self.assertIn("EXC_BAD_ACCESS", text)
        self.assertNotIn("not ours", text)
        self.assertNotIn("ancient", text)

    def test_with_no_crash_it_says_so_plainly(self):
        self.assertIn("no crash", report.crash_text(self.tmp / "nowhere"))

    def test_only_the_end_of_a_long_log_is_taken(self):
        (self.logs / "gil.log").write_text("\n".join(f"row {i}" for i in range(2000)), encoding="utf-8")
        text = self.build()
        self.assertIn("row 1999", text)
        self.assertNotIn("row 100\n", text)

    def test_the_camera_state_shows_what_the_camera_process_last_said(self):
        self.files.status.write_text(json.dumps({"phase": "permission", "msg": "Waiting for you"}), encoding="utf-8")
        text = report.camera_state(self.files)
        self.assertIn("Waiting for you", text)
        self.assertIn("last gesture: (none)", text)

    def test_a_broken_setup_does_not_stop_the_report(self):
        with patch.object(setup_flow, "state", side_effect=RuntimeError("x")):
            self.assertIn("couldn't read the setup", report.setup_progress())


class TestSavingIt(_Home):
    def test_it_is_a_text_file_in_g_i_ls_own_logs_folder_not_the_desktop(self):
        path = report.save("hello", now=datetime(2026, 12, 5, 9, 30, 15))
        self.assertEqual(path.parent, self.logs / "Reports")
        self.assertEqual(path.name, "GIL problem report 2026-12-05 093015.txt")
        self.assertEqual(path.read_text(encoding="utf-8"), "hello")
        self.assertNotIn("Desktop", str(path))

    def test_old_reports_are_tidied_away(self):
        folder = self.logs / "Reports"
        for i in range(report.KEEP_REPORTS + 4):
            p = report.save("x", now=datetime(2026, 12, 5, 9, i))
            os.utime(p, (1_700_000_000 + i,) * 2)
        kept = sorted(folder.glob("*.txt"))
        self.assertEqual(len(kept), report.KEEP_REPORTS)

    def test_a_full_disk_gives_none_not_a_crash(self):
        with patch.object(Path, "mkdir", side_effect=OSError("full")):
            self.assertIsNone(report.save("x"))


class TestSendingIt(_Home):
    def send(self, note="", **kw):
        calls = {"copy": [], "reveal": [], "link": []}
        out = report.send(note, copy=lambda t: calls["copy"].append(t) or True, reveal=lambda p: calls["reveal"].append(p) or True,
                          open_link=lambda u: calls["link"].append(u) or True, results=_results(), **kw)
        return out, calls

    def test_one_press_saves_copies_and_shows_the_file(self):
        out, calls = self.send("it crashed")
        self.assertTrue(out["ok"])
        self.assertTrue(out["copied"] and out["shown"])
        self.assertTrue(Path(out["path"]).is_file())
        self.assertEqual(calls["copy"][0], Path(out["path"]).read_text(encoding="utf-8"))
        self.assertEqual(calls["reveal"], [Path(out["path"])])
        self.assertIn("it crashed", calls["copy"][0])

    def test_with_nobody_to_email_it_tells_the_person_what_to_do_in_plain_words(self):
        out, calls = self.send()
        self.assertEqual(calls["link"], [])
        self.assertFalse(out["mailed"])
        self.assertIn("whoever gave you G.I.L.", out["message"])
        self.assertIn("Cmd+V", out["message"])
        self.assertNotIn("Omri", out["message"])

    def test_with_an_address_an_email_opens_ready_to_send(self):
        with patch.dict(os.environ, {"GIL_HELPER_EMAIL": "helper@example.com"}):
            out, calls = self.send("black picture")
        self.assertTrue(out["mailed"])
        link = calls["link"][0]
        self.assertTrue(link.startswith("mailto:helper%40example.com?subject=G.I.L.%20problem%20report&body="), link)
        self.assertIn("Cmd%2BV", link)
        self.assertIn("black%20picture", link)
        self.assertIn("helper@example.com", out["message"])
        self.assertLess(len(link), 1500)                      # the report itself is pasted, never put in the link

    def test_an_address_that_is_not_an_address_is_ignored(self):
        with patch.dict(os.environ, {"GIL_HELPER_EMAIL": "not an address"}):
            self.assertEqual(report.helper_email(), "")

    def test_the_address_typed_in_the_setup_is_used_and_beats_the_built_in_one(self):
        with patch.object(setup_flow, "saved_value", lambda key: "dad@example.com" if key == "helper_email" else None), \
                patch.object(report, "HELPER_EMAIL", "builtin@example.com"):
            self.assertEqual(report.helper_email(), "dad@example.com")
        with patch.object(setup_flow, "saved_value", lambda key: None), patch.object(report, "HELPER_EMAIL", "builtin@example.com"):
            self.assertEqual(report.helper_email(), "builtin@example.com")

    def test_the_public_build_names_nobody(self):
        self.assertEqual(helper.HELPER_EMAIL, "")
        self.assertEqual(report.helper_email(), "")

    def test_if_the_clipboard_and_finder_fail_the_file_still_exists(self):
        out = report.send("x", copy=lambda t: False, reveal=lambda p: (_ for _ in ()).throw(OSError("no finder")),
                          open_link=lambda u: True, results=_results())
        self.assertTrue(out["ok"])
        self.assertFalse(out["copied"] or out["shown"])
        self.assertTrue(Path(out["path"]).is_file())

    def test_when_nothing_at_all_works_the_person_is_told_what_to_do_instead(self):
        with patch.object(Path, "mkdir", side_effect=OSError("full")):
            out = report.send("x", copy=lambda t: False, reveal=lambda p: False, open_link=lambda u: False, results=_results())
        self.assertFalse(out["ok"])
        self.assertIn("tell whoever gave you G.I.L.", out["message"])

    def test_a_check_that_breaks_still_gives_a_report(self):
        (self.logs / "gil.log").write_text("the last thing it did\n", encoding="utf-8")
        with patch.object(report, "build", side_effect=RuntimeError("the self-check blew up")):
            out, calls = self.send("help")
        self.assertTrue(out["ok"])
        self.assertIn("the self-check blew up", calls["copy"][0])
        self.assertIn("the last thing it did", calls["copy"][0])

    def test_the_default_hands_are_the_macs_own_programs(self):
        with Sys() as s, patch.object(report, "build", return_value="text"):
            out = report.send("x")
        self.assertTrue(out["ok"])
        self.assertTrue(s.ran("pbcopy"))
        self.assertEqual(s.ran("open")[0][1], "-R")

    def test_the_note_box_returns_what_was_typed_and_none_for_cancel(self):
        self.assertEqual(report.ask_note(lambda script, t=0: (0, "  my words \n", "")), "my words")
        self.assertIsNone(report.ask_note(lambda script, t=0: (1, "", "execution error: User canceled. (-128)")))
        seen = []
        report.ask_note(lambda script, t=0: seen.append(script) or (0, "", ""))
        self.assertIn("What went wrong?", seen[0])


class TestTheMenuItemAndTheButtons(_Home):
    def controller(self, **kw):
        return mac_app.Controller(MagicMock(), MagicMock(), lambda *a, **k: True, lambda t: True, lambda: "report", "/logs", **kw)

    def test_the_menu_makes_the_report_and_says_what_it_did(self):
        sent = []
        ctl = self.controller(send_report=lambda note: sent.append(note) or {"message": "ready!"}, ask_note=lambda: "it is black")
        self.assertEqual(ctl.send_problem_report(), "ready!")
        self.assertEqual(sent, ["it is black"])

    def test_cancel_in_the_note_box_makes_no_report(self):
        sent = []
        ctl = self.controller(send_report=lambda note: sent.append(note) or {"message": "ready!"}, ask_note=lambda: None)
        self.assertEqual(ctl.send_problem_report(), "")
        self.assertEqual(sent, [])

    def test_both_pages_have_the_button_and_the_server_answers_it(self):
        for name in ("mac_check.html", "mac_setup.html"):
            html = (ROOT / "web_chat" / name).read_text(encoding="utf-8")
            self.assertIn("mac_send_report", html, name)
            self.assertIn("problem report", html.lower(), name)
        self.assertIn("mac_send_report", checks.api())
        self.assertIn("mac_send_report", setup_flow.api())

    def test_the_answer_comes_from_the_report_module(self):
        with patch.object(report, "send", return_value={"ok": True, "message": "m"}) as send:
            self.assertEqual(checks.api_send_report("note")["message"], "m")
        send.assert_called_once_with("note")

    def test_the_last_setup_step_lets_the_person_save_the_address_and_send_a_report(self):
        step = setup_flow._step_finish({})
        self.assertEqual([f["name"] for f in step["fields"]], ["helper_email"])
        ids = [a["id"] for a in step["actions"]]
        self.assertIn("finish.contact", ids)
        self.assertIn("finish.send_report", ids)
        self.assertTrue(setup_flow.do("finish.contact", {"helper_email": "nobody"})["ok"] is False)
        ok = setup_flow.do("finish.contact", {"helper_email": " dad@example.com "})
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(setup_flow.saved_value("helper_email"), "dad@example.com")
        self.assertTrue(setup_flow.do("finish.contact", {"helper_email": ""})["ok"])
        self.assertEqual(setup_flow.saved_value("helper_email"), "")

    def test_no_page_or_message_in_the_mac_app_names_the_person_who_made_it(self):
        for rel in ("web_chat/mac_check.html", "web_chat/mac_setup.html", "mac/report.py", "mac/helper.py", "mac/READ-ME-FIRST.txt"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("Omri", text, rel)


class TestPermissionsThatMacOSMustListAndAnswer(unittest.TestCase):
    def test_screen_recording_is_read_from_the_system_even_without_the_quartz_wrapper(self):
        with Sys(quartz=None, cg={"CGPreflightScreenCaptureAccess": True}):
            self.assertEqual(permissions.screen_recording_status(), "granted")
        with Sys(quartz=None, cg={"CGPreflightScreenCaptureAccess": False}):
            self.assertEqual(permissions.screen_recording_status(), "denied")
        with Sys(quartz=None):
            self.assertEqual(permissions.screen_recording_status(), "unknown")

    def test_asking_for_screen_recording_raises_macos_box_through_the_system_library(self):
        with Sys(quartz=None, cg={"CGPreflightScreenCaptureAccess": False, "CGRequestScreenCaptureAccess": False}) as s:
            self.assertEqual(permissions.request_screen_recording(), "denied")
            self.assertEqual(s.ran("open"), [])                                    # it asked; it did not just open Settings
        with Sys(quartz=None, cg={"CGPreflightScreenCaptureAccess": True}):
            self.assertEqual(permissions.request_screen_recording(), "granted")

    def test_with_no_such_question_on_this_mac_the_person_is_sent_to_the_page(self):
        with Sys(quartz=None) as s:
            permissions.request_screen_recording()
        self.assertIn("Privacy_ScreenCapture", s.ran("open")[0][1])

    def test_input_monitoring_the_same_way(self):
        with Sys(quartz=None, cg={"CGPreflightListenEventAccess": False, "CGRequestListenEventAccess": True}):
            self.assertEqual(permissions.input_monitoring_status(), "denied")
            self.assertEqual(permissions.request_input_monitoring(), "granted")

    def test_asking_for_accessibility_works_without_pyobjcs_wrapper(self):
        """This is the bug: with no ApplicationServices wrapper the box was never shown, so G.I.L. never appeared in the list."""
        with Sys(appsvc=None, ax_prompt="denied") as s, patch.object(permissions, "accessibility_status", lambda: "denied"):
            self.assertEqual(permissions.request_accessibility(), "denied")
            self.assertEqual(s.ran("open"), [])
        with Sys(appsvc=None, ax_prompt=None) as s, patch.object(permissions, "accessibility_status", lambda: "denied"):
            permissions.request_accessibility()
            self.assertIn("Privacy_Accessibility", s.ran("open")[0][1])         # last resort: at least open the page

    def test_the_wrapper_is_still_used_when_it_is_there(self):
        app = FakeAppServices(trusted=False)
        with Sys(appsvc=app, foundation=MagicMock(), ax_prompt="granted"):
            self.assertEqual(permissions.request_accessibility(), "denied")
        self.assertTrue(hasattr(app, "prompted"))

    def test_nothing_is_asked_when_it_is_already_allowed(self):
        with Sys(appsvc=FakeAppServices(trusted=True)) as s:
            self.assertEqual(permissions.request_accessibility(), "granted")
        self.assertEqual(s.ran("open"), [])

    def test_the_camera_question_waits_a_little_for_the_answer_when_the_button_is_pressed(self):
        av = FakeAV(video=0)
        ticks = {"n": 0}

        def sleep(_):
            ticks["n"] += 1
            if ticks["n"] == 3:
                av.state["vide"] = 3
        with Sys(av=av), patch.object(permissions, "ASK_WAIT", 8.0), patch.object(permissions.time, "sleep", sleep):
            self.assertEqual(permissions.request("camera"), "granted")

    def test_show_the_app_in_finder(self):
        with Sys() as s, patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            self.assertTrue(permissions.reveal_app())
        self.assertEqual(s.ran("open")[0][1:], ["-R", str(Path("/Applications/GIL.app"))])

    def test_start_over_for_one_permission_uses_tccutil_with_the_apps_own_name(self):
        with Sys() as s, patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            ok, message = permissions.reset("screen")
        self.assertTrue(ok, message)
        self.assertEqual(s.ran("tccutil")[0][1:], ["reset", "ScreenCapture", "com.omri.gil"])
        self.assertIn("Ask for access", message)

    def test_start_over_only_makes_sense_for_the_installed_app(self):
        with Sys() as s, patch.object(paths, "bundle_path", lambda: None):
            ok, _ = permissions.reset("camera")
        self.assertFalse(ok)
        self.assertEqual(s.ran("tccutil"), [])

    def test_start_over_says_so_when_macos_refuses(self):
        with Sys(run={"tccutil": (1, "", "boom")}), patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            ok, message = permissions.reset("camera")
        self.assertFalse(ok)
        self.assertIn("boom", message)

    def test_the_apps_name_in_the_privacy_database_is_the_one_the_app_is_built_with(self):
        spec = (ROOT / "mac" / "gil-app.spec").read_text(encoding="utf-8")
        self.assertIn(f'bundle_identifier="{permissions.BUNDLE_ID}"', spec)

    def test_each_row_gets_the_buttons_that_can_help_in_its_state(self):
        app = Path("/Applications/GIL.app")
        with patch.object(paths, "bundle_path", lambda: app):
            asked = [v for v, _ in permissions.button_verbs("camera", "not_asked")]
            self.assertEqual(asked, ["request", "settings", "finder"])
            denied = [v for v, _ in permissions.button_verbs("camera", "denied")]
            self.assertEqual(denied, ["settings", "finder", "reset"])                       # asking again would do nothing
            ax = [v for v, _ in permissions.button_verbs("accessibility", "denied")]
            self.assertEqual(ax, ["request", "settings", "finder", "reset"])               # but this one shows its box every time
            self.assertEqual(permissions.button_verbs("camera", "granted"), [])
            self.assertEqual(permissions.button_verbs("camera", "denied")[1][1], "Show GIL in Finder")
        with patch.object(paths, "bundle_path", lambda: None):                             # run from source: Terminal is the host
            self.assertEqual([v for v, _ in permissions.button_verbs("camera", "denied")], ["settings"])

    def test_the_words_after_ask_for_access_no_longer_say_ask_for_access(self):
        self.assertNotIn("Ask for access", permissions.after_request_text("camera", "not_asked"))
        self.assertIn("press OK", permissions.after_request_text("camera", "not_asked"))
        self.assertIn("Finder", permissions.after_request_text("accessibility", "denied"))
        self.assertEqual(permissions.after_request_text("camera", "granted"), "Allowed.")

    def test_the_help_for_a_switched_off_permission_covers_a_missing_row_and_a_stuck_switch(self):
        text = permissions.fix_text("camera", "denied")
        for needle in ("isn't in the list", "Finder", "“+”", "Start over for this one"):
            self.assertIn(needle, text)

    def test_the_checks_page_offers_those_buttons_and_the_server_understands_them(self):
        with Sys(av=FakeAV(video=2)), patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            result = checks.check_camera_permission()
            ids = [a["id"] for a in result.actions]
            self.assertEqual(ids, ["settings:camera", "finder:camera", "reset:camera"])
            for action in ids:
                self.assertIn(action.partition(":")[0], checks._DOERS)
            self.assertTrue(checks.api_do("finder:camera")["ok"])
            self.assertIn("drag", checks.api_do("finder:camera")["message"].lower())
            self.assertTrue(checks.api_do("reset:camera")["ok"])

    def test_the_setup_page_offers_the_same_buttons(self):
        with Sys(av=FakeAV(video=2)), patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            row = [i for i in setup_flow.permission_items() if i["kind"] == "camera"][0]
        self.assertEqual([b["id"] for b in row["buttons"]], ["perm.settings:camera", "perm.finder:camera", "perm.reset:camera"])
        with Sys(), patch.object(paths, "bundle_path", lambda: Path("/Applications/GIL.app")):
            self.assertTrue(setup_flow.do("perm.finder:camera")["ok"])
            self.assertTrue(setup_flow.do("perm.reset:camera")["ok"])


class TestTheCameraIsOnlyOnWhenPicturesArrive(_Home):
    def run_wait(self, status, timeout=3.0):
        """camera_comes_up with a clock that moves 0.5 s each time it sleeps, and a status file that changes as it goes."""
        t = {"now": 1000.0}
        steps = list(status)

        def sleep(seconds):
            t["now"] += seconds
            if steps:
                self.write(steps.pop(0), t["now"])
        self.write(steps.pop(0), t["now"])
        return checks.camera_comes_up(timeout, self.files, sleep=sleep, clock=lambda: t["now"])

    def write(self, st, now):
        if st is None:
            return
        self.files.status.write_text(json.dumps(dict(st, ts=now)), encoding="utf-8")

    def test_pictures_arriving_means_on(self):
        out = self.run_wait([{"phase": "model", "frames": 0}, {"phase": "model", "frames": 9, "size": [640, 480], "model_ready": False}])
        self.assertTrue(out["ok"], out)
        self.assertIn("pictures are arriving", out["message"])
        self.assertIn("640×480", out["message"])
        self.assertIn("hand model is still loading", out["message"])

    def test_waiting_for_the_person_to_answer_macos_is_not_on(self):
        out = self.run_wait([{"phase": "permission", "msg": "Waiting for you to press OK on the camera question…"}] * 8)
        self.assertFalse(out["ok"])
        self.assertTrue(out["waiting"])
        self.assertIn("press OK", out["message"])

    def test_an_answer_that_comes_in_time_turns_it_on(self):
        out = self.run_wait([{"phase": "permission", "msg": "Waiting"}, {"phase": "permission", "msg": "Waiting"},
                             {"phase": "ready", "frames": 12, "size": [640, 480], "model_ready": True}])
        self.assertTrue(out["ok"], out)

    def test_an_error_is_reported_as_it_is(self):
        out = self.run_wait([{"phase": "error", "msg": "No camera found, or another app is using it."}])
        self.assertFalse(out["ok"])
        self.assertIn("No camera found", out["message"])

    def test_a_camera_process_that_never_speaks_is_not_called_on(self):
        out = self.run_wait([None] * 10)
        self.assertFalse(out["ok"])
        self.assertIn("hasn't started", out["message"])
        self.assertIn("problem report", out["message"])

    def test_the_button_says_the_same_thing(self):
        svc = MagicMock()
        svc.start.return_value = "Gesture detection is on."
        svc.is_on.return_value = True
        with patch.object(svc_mod, "get", return_value=svc), \
                patch.object(checks, "camera_comes_up", return_value={"ok": False, "message": "waiting for the camera box"}):
            out = checks.api_do("gestures:on")
        self.assertFalse(out["ok"])
        self.assertIn("waiting", out["message"])
        svc.is_on.return_value = False
        svc.start.return_value = "Gesture detection needs cv2."
        with patch.object(svc_mod, "get", return_value=svc):
            out = checks.api_do("gestures:on")
        self.assertEqual(out, {"ok": False, "message": "Gesture detection needs cv2."})

    def test_the_menu_sign_is_a_hand_only_when_it_is_really_looking(self):
        title = mac_app.Controller.menu_title
        self.assertEqual(title({"on": False}), "◈")
        self.assertEqual(title({"on": True, "phase": "starting"}), "◈ ✋…")
        self.assertEqual(title({"on": True, "phase": "ready"}), "◈ ✋")
        self.assertEqual(title({"on": True, "phase": "error"}), "◈ ✋!")
        self.assertEqual(title({"on": True, "phase": "starting", "needs_permission": True}), "◈ ✋!")

    def test_the_menu_line_says_when_it_needs_the_person(self):
        line = mac_app.Controller.status_line({"on": True, "phase": "starting", "needs_permission": True,
                                               "message": "Waiting for you to press OK on the camera question…"})
        self.assertTrue(line.startswith("Needs your OK:"), line)

    def test_the_service_tells_the_screens_when_the_camera_process_is_waiting_for_the_person(self):
        svc = svc_mod.GestureService()
        svc._on = True
        now = time.time()
        with patch.object(svc_mod, "read_status", return_value={"phase": "permission", "msg": "Waiting", "ts": now}):
            snap = svc.snapshot()
        self.assertTrue(snap["needs_permission"])
        self.assertEqual(snap["phase"], "starting")                      # (the shared gesture page only knows these phases)
        with patch.object(svc_mod, "read_status", return_value={"phase": "permission", "msg": "Waiting", "ts": now - 60}):
            self.assertFalse(svc.snapshot()["needs_permission"])
        with patch.object(svc_mod, "read_status", return_value={"phase": "ready", "ts": now}):
            self.assertFalse(svc.snapshot()["needs_permission"])


class TestTheAppAsksForTheCameraBeforeItsHelperDoes(unittest.TestCase):
    def test_not_asked_yet_means_the_app_asks(self):
        av = FakeAV(video=0)
        with Sys(av=av):
            mac_backend.MacBackend().before_launch()
        self.assertEqual(av.requested, ["vide"])

    def test_already_answered_means_nothing_is_asked_again(self):
        for state in (2, 3):
            av = FakeAV(video=state)
            with Sys(av=av):
                mac_backend.MacBackend().before_launch()
            self.assertEqual(av.requested, [])

    def test_the_service_calls_it_just_before_it_starts_the_camera_process(self):
        events = []
        backend = MagicMock()
        backend.before_launch.side_effect = lambda: events.append("ask")
        backend.viewer_command.return_value = ["/x/GIL", "--camera-worker"]
        backend.viewer_cwd.return_value = None
        svc = svc_mod.GestureService()
        with patch("gesture_platform.backend", return_value=backend), \
                patch.object(svc_mod.subprocess, "Popen", side_effect=lambda *a, **k: events.append("start") or MagicMock(pid=1)):
            svc._launch_viewer()
        self.assertEqual(events, ["ask", "start"])

    def test_a_failure_to_ask_does_not_stop_the_camera_from_starting(self):
        backend = MagicMock()
        backend.before_launch.side_effect = RuntimeError("no AVFoundation")
        backend.viewer_command.return_value = ["/x/GIL", "--camera-worker"]
        backend.viewer_cwd.return_value = None
        svc = svc_mod.GestureService()
        with patch("gesture_platform.backend", return_value=backend), patch.object(svc_mod.subprocess, "Popen") as popen:
            svc._launch_viewer()
        popen.assert_called_once()


class TestTheCameraProcessWritesDownWhatItDoes(_Home):
    def test_its_output_goes_to_a_log_file_the_report_can_show(self):
        with patch.object(mac_app.os, "dup2") as dup2, patch.object(sys, "stdout", sys.stdout), patch.object(sys, "stderr", sys.stderr), \
                patch("faulthandler.enable") as fault:
            ok = mac_app.write_output_to_log("camera.log")
            print("[G.I.L. CAMERA] hello from the helper")
            handle = sys.stdout
        self.assertTrue(ok)
        self.assertEqual(dup2.call_count, 2)                      # the error channel too: macOS and OpenCV write there
        fault.assert_called_once()
        handle.flush()
        text = (self.logs / "camera.log").read_text(encoding="utf-8")
        self.assertIn("--- camera process", text)
        self.assertIn("hello from the helper", text)
        handle.close()

    def test_an_overgrown_log_starts_afresh(self):
        (self.logs / "camera.log").write_text("x" * 450_000, encoding="utf-8")
        with patch.object(mac_app.os, "dup2"), patch.object(sys, "stdout", sys.stdout), patch.object(sys, "stderr", sys.stderr), \
                patch("faulthandler.enable"):
            mac_app.write_output_to_log("camera.log")
            sys.stdout.close()
        self.assertLess((self.logs / "camera.log").stat().st_size, 1000)

    def test_only_the_installed_app_redirects_its_output(self):
        with patch.object(mac_app, "write_output_to_log") as w, patch.object(paths, "is_frozen", lambda: False), \
                patch.object(cw, "main", return_value=0):
            mac_app.main(["--camera-worker"])
        w.assert_not_called()
        with patch.object(mac_app, "write_output_to_log") as w, patch.object(paths, "is_frozen", lambda: True), \
                patch.object(cw, "main", return_value=0):
            mac_app.main(["--camera-worker"])
        w.assert_called_once_with("camera.log")

    def test_a_test_run_with_a_picture_keeps_talking_to_the_screen_because_the_build_reads_it_there(self):
        with patch.object(mac_app, "write_output_to_log") as w, patch.object(paths, "is_frozen", lambda: True), \
                patch.object(cw, "main", return_value=0):
            mac_app.main(["--camera-worker", "--source", "blank.png", "--max-seconds", "45"])
        w.assert_not_called()


class TestTheFaceScanUsesTheAppsOwnCamera(_Home):
    """The first person's face registration failed. The scan page asked the BROWSER for the camera, which needs a second permission
    (for the browser) that isn't the one the person is told about. On a Mac the picture now comes from G.I.L.'s own camera."""

    def setUp(self):
        super().setUp()
        import face_login, gilplat
        self.fl, self.gilplat = face_login, gilplat
        self.svc = MagicMock()
        self.svc.is_on.return_value = False

    def test_off_a_mac_the_browser_camera_is_used_as_before(self):
        with patch.object(self.gilplat, "IS_MAC", False):
            self.assertIsNone(self.fl._start_app_camera())

    def test_on_a_mac_the_scan_starts_the_apps_camera_and_stops_it_afterwards(self):
        with patch.object(self.gilplat, "IS_MAC", True), patch.object(svc_mod, "get", return_value=self.svc):
            self.svc.start.side_effect = lambda implicit=False: self.svc.is_on.configure_mock(return_value=True)
            started = self.fl._start_app_camera()
            self.assertTrue(started)
            self.svc.start.assert_called_once_with(implicit=True)
            self.fl._stop_app_camera(started)
        self.svc.camera_window_closed.assert_called_once()              # (stops it only if the scan is what started it)

    def test_a_camera_that_was_already_on_is_left_on(self):
        self.svc.is_on.return_value = True
        with patch.object(self.gilplat, "IS_MAC", True), patch.object(svc_mod, "get", return_value=self.svc):
            started = self.fl._start_app_camera()
            self.fl._stop_app_camera(started)
        self.assertFalse(started)
        self.svc.start.assert_not_called()
        self.svc.camera_window_closed.assert_not_called()

    def test_a_camera_that_cannot_start_falls_back_to_the_browsers(self):
        with patch.object(self.gilplat, "IS_MAC", True), patch.object(svc_mod, "get", return_value=self.svc):
            self.assertIsNone(self.fl._start_app_camera())                # start() did not switch it on
        with patch.object(self.gilplat, "IS_MAC", True), patch.object(svc_mod, "get", side_effect=RuntimeError("x")):
            self.assertIsNone(self.fl._start_app_camera())
        self.fl._stop_app_camera(None)
        self.fl._stop_app_camera(False)

    def scan_server(self, started):
        """Run the real scanner server (no window) and give back its address and a way to finish it."""
        seen = {}
        fake_faces = MagicMock()
        fake_faces.FaceID.return_value.has_enrolled.return_value = True

        def open_window(url):
            seen["url"] = url
            return None
        patches = [patch.dict(sys.modules, {"face_id": fake_faces}), patch.object(self.fl, "_open_fullscreen", open_window),
                   patch.object(self.fl, "_start_app_camera", lambda: started), patch.object(self.fl, "_stop_app_camera", lambda s: seen.update(stopped=s))]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        thread = threading.Thread(target=lambda: seen.update(result=self.fl._run_scanner(mode="enroll", enroll_name="Test", timeout=5)), daemon=True)
        thread.start()
        for _ in range(100):
            if "url" in seen:
                break
            time.sleep(0.05)
        base = seen["url"].split("/scan")[0]

        def finish():
            urllib.request.urlopen(urllib.request.Request(base + "/api", data=json.dumps({"method": "scan_cancel", "args": []}).encode(),
                                                          headers={"Content-Type": "application/json"}), timeout=5).read()
            thread.join(5)
        return seen, base, finish

    def get(self, url):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    def test_the_page_is_told_to_take_its_picture_from_the_app(self):
        seen, base, finish = self.scan_server(started=True)
        try:
            self.assertIn("mode=enroll&source=app", seen["url"])
        finally:
            finish()
        self.assertTrue(seen["stopped"])

    def test_without_the_apps_camera_the_page_is_not_told_to(self):
        seen, base, finish = self.scan_server(started=None)
        try:
            self.assertNotIn("source=app", seen["url"])
        finally:
            finish()

    def test_the_page_can_fetch_the_newest_picture_and_what_the_camera_is_waiting_for(self):
        frame = self.tmp / "gil_cam_frame.jpg"
        frame.write_bytes(b"\xff\xd8\xff-a-picture-\xff\xd9")
        status = self.tmp / "gil_gesture_status.json"
        seen, base, finish = self.scan_server(started=True)
        try:
            with patch.object(svc_mod, "viewer_alive", lambda: False):
                self.assertEqual(self.get(base + "/frame.jpg?t=1")[0], 404)              # nothing is running: no picture, no guessing
            with patch.object(svc_mod, "viewer_alive", lambda: True), patch.object(svc_mod, "FRAME_FILE", frame):
                code, kind, body = self.get(base + "/frame.jpg?t=2")
            self.assertEqual((code, kind), (200, "image/jpeg"))
            self.assertIn(b"a-picture", body)
            status.write_text(json.dumps({"phase": "permission", "msg": "Waiting for you", "ts": time.time()}), encoding="utf-8")
            with patch.object(svc_mod, "read_status", lambda: json.loads(status.read_text(encoding="utf-8"))):
                code, kind, body = self.get(base + "/camera.json?t=3")
                self.assertEqual(json.loads(body), {"phase": "permission", "msg": "Waiting for you"})
                status.write_text(json.dumps({"phase": "permission", "msg": "old", "ts": time.time() - 60}), encoding="utf-8")
                self.assertEqual(json.loads(self.get(base + "/camera.json")[2])["phase"], "")      # an old note is not a live one
            self.assertEqual(self.get(base + "/nothing-here")[0], 404)
        finally:
            finish()

    def test_the_page_uses_the_apps_picture_and_still_falls_back_to_the_browser(self):
        html = (ROOT / "web_chat" / "scan.html").read_text(encoding="utf-8")
        for needle in ("source", "/frame.jpg", "/camera.json", "startAppCamera", "getUserMedia", "usingApp"):
            self.assertIn(needle, html, needle)
        self.assertLess(html.index("startAppCamera()"), html.index("getUserMedia"))        # tried first, the browser second

    def test_the_face_step_tells_the_person_about_the_one_permission_that_matters(self):
        with patch.object(setup_flow, "_face_models", lambda: True), patch.object(setup_flow.accounts, "usernames", lambda: ["Dad"]),                 patch.object(setup_flow, "_face_names", lambda: []):
            text = setup_flow._step_face({})["detail"]
        self.assertIn("allow the camera for G.I.L.", text)
        self.assertNotIn("your browser", text)


if __name__ == "__main__":
    unittest.main()
