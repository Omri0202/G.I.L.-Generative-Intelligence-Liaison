"""
Tests for the Mac app's own parts: the camera worker, the on-screen sign, the setup & self-check and
the self-check command. macOS is faked (tests/macfakes.py) and the camera is a picture, so these run anywhere.
"""
import sys, os, json, re, shutil, tempfile, time, unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gesture_catalog as cat
import gesture_service as svc_mod
import gestures
from mac import camera_worker as cw, checks, cli, overlay, paths, permissions
from tests.macfakes import FakeAV, FakeAppServices, FakeQuartz, Sys
from tests.test_gestures import _hand

try:
    import cv2
    import numpy as np
except Exception:                         # the picture tests need OpenCV; everything else still runs
    cv2 = np = None

needs_cv2 = unittest.skipIf(cv2 is None, "OpenCV isn't installed")
ROOT = Path(__file__).resolve().parent.parent


def _hand3(fingers="....", **kw):
    """A hand like MediaPipe gives: every landmark has x, y and z."""
    return [SimpleNamespace(x=p.x, y=p.y, z=0.0) for p in _hand(fingers, **kw)]


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gil_mac_test_"))
        self.files = cw.Files(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ── the state files must be the ones the shared code reads ────────────────────

class TestFileNamesMatchTheSharedCode(unittest.TestCase):

    def test_names_match_the_service_the_watcher_and_the_windows_viewer(self):
        f = cw.Files()
        self.assertEqual(f.status, svc_mod.STATUS_FILE)
        self.assertEqual(f.frame, svc_mod.FRAME_FILE)
        self.assertEqual(f.kill, svc_mod.KILL_FILE)
        self.assertEqual(f.preview, svc_mod.PREVIEW_FILE)
        self.assertEqual(f.preview_flag, svc_mod.PREVIEW_FLAG)
        self.assertEqual(f.rec_ctl, svc_mod.REC_CTL)
        self.assertEqual(f.rec_out, svc_mod.REC_OUT)
        self.assertEqual(f.gesture, gestures.GESTURE_FILE)
        src = (ROOT / "camera_viewer.py").read_text(encoding="utf-8")
        for attr, const in (("frame", "FRAME_FILE"), ("gesture", "GESTURE_FILE"), ("kill", "KILL_FILE"),
                            ("status", "STATUS_FILE"), ("preview", "PREVIEW_FILE")):
            name = re.search(rf'{const}\s*=\s*_TMP / "([^"]+)"', src)
            self.assertIsNotNone(name, const)
            self.assertEqual(getattr(f, attr).name, name.group(1), const)

    def test_the_windows_viewer_and_the_mac_worker_use_one_classifier(self):
        src = (ROOT / "camera_viewer.py").read_text(encoding="utf-8")
        self.assertIn("from gesture_classify import", src)
        self.assertNotIn("def classify_gesture", src)
        self.assertIn("from gesture_classify import classify_gesture", (ROOT / "mac" / "camera_worker.py").read_text(encoding="utf-8"))


# ── the camera worker ─────────────────────────────────────────────────────────

class TestParentAlive(unittest.TestCase):
    def test_no_parent_means_stay(self):
        self.assertTrue(cw.parent_alive(0))

    def test_adopted_by_launchd_means_the_parent_is_gone(self):
        self.assertFalse(cw.parent_alive(500, getppid=lambda: 1))

    def test_a_live_parent_and_a_dead_one(self):
        self.assertTrue(cw.parent_alive(500, getppid=lambda: 500, kill=lambda p, s: None))

        def gone(p, s):
            raise ProcessLookupError
        self.assertFalse(cw.parent_alive(500, getppid=lambda: 500, kill=gone))

    def test_a_parent_we_may_not_signal_is_still_there(self):
        def denied(p, s):
            raise PermissionError
        self.assertTrue(cw.parent_alive(500, getppid=lambda: 500, kill=denied))


class TestCameraPermissionWait(_Tmp):

    def run_wait(self, av, **kw):
        statuses = []
        clock = {"t": 0.0}
        with Sys(av=av):
            ok = cw.wait_for_camera_permission(
                permissions, lambda *a, **k: statuses.append((a, k)), self.files,
                sleep=lambda s: clock.__setitem__("t", clock["t"] + s), clock=lambda: clock["t"], **kw)
        return ok, statuses

    @staticmethod
    def allow_on_call(av, n):
        """After the n-th look at the camera permission, the user has pressed Allow."""
        seen, real = {"n": 0}, permissions.camera_status

        def status():
            seen["n"] += 1
            if seen["n"] == n:
                av.state["vide"] = 3
            return real()
        return patch.object(permissions, "camera_status", status)

    def test_allowed_goes_straight_on(self):
        ok, st = self.run_wait(FakeAV(video=3))
        self.assertTrue(ok)
        self.assertEqual(st, [])

    def test_first_time_it_asks_macos_and_waits_for_the_answer(self):
        av = FakeAV(video=0)
        with self.allow_on_call(av, 4):
            ok, st = self.run_wait(av)
        self.assertTrue(ok)
        self.assertEqual(av.requested, ["vide"])
        self.assertTrue(any("press OK" in a[1] for a, k in st))
        self.assertTrue(all(a[0] == "permission" for a, k in st))        # so the service doesn't kill it meanwhile

    def test_denied_says_exactly_what_to_click_and_keeps_waiting_until_allowed(self):
        av = FakeAV(video=2)
        with self.allow_on_call(av, 6), patch.object(permissions, "host_name", lambda: "GIL"):
            ok, st = self.run_wait(av)
        self.assertTrue(ok)
        self.assertEqual(av.requested, [])                                # it doesn't ask again: macOS won't
        msg = st[0][0][1]
        self.assertIn("Camera", msg)
        self.assertIn("GIL", msg)
        self.assertEqual(st[0][1].get("permission"), "denied")

    def test_giving_up_ends_with_an_error_the_page_can_show(self):
        ok, st = self.run_wait(FakeAV(video=2), timeout=5.0)
        self.assertFalse(ok)
        self.assertEqual(st[-1][0][0], "error")

    def test_a_kill_file_or_a_vanished_parent_ends_the_wait(self):
        self.files.kill.write_text("kill")
        self.assertFalse(self.run_wait(FakeAV(video=2))[0])
        self.files.kill.unlink()
        self.assertFalse(self.run_wait(FakeAV(video=2), parent_pid=9, alive=lambda pid: False)[0])

    def test_when_macos_cannot_say_it_just_goes_ahead(self):
        clock = {"t": 0.0}
        with Sys():                                                       # no AVFoundation at all
            self.assertTrue(cw.wait_for_camera_permission(permissions, lambda *a, **k: None, self.files,
                                                          sleep=lambda s: None, clock=lambda: clock["t"]))


class TestOpenCamera(unittest.TestCase):

    class Cap:
        def __init__(self, opens=True, frames=True):
            self.opens, self.frames, self.released = opens, frames, False

        def isOpened(self):
            return self.opens

        def read(self):
            return (True, object()) if self.frames else (False, None)

        def release(self):
            self.released = True

    def fake_cv2(self, caps):
        calls = []

        def vc(idx, backend=None):
            calls.append((idx, backend))
            return caps[idx] if idx in caps else self.Cap(opens=False)
        return SimpleNamespace(VideoCapture=vc, CAP_AVFOUNDATION=1200), calls

    def test_uses_the_avfoundation_backend_and_the_first_working_camera(self):
        cv, calls = self.fake_cv2({0: self.Cap(opens=False), 1: self.Cap()})
        cap, idx = cw.open_camera(cv, sleep=lambda s: None)
        self.assertEqual(idx, 1)
        self.assertEqual(calls[0], (0, 1200))

    def test_a_camera_that_opens_but_sends_nothing_is_skipped(self):
        dead = self.Cap(frames=False)
        cv, _ = self.fake_cv2({0: dead, 1: self.Cap()})
        t = {"t": 0.0}
        cap, idx = cw.open_camera(cv, sleep=lambda s: t.__setitem__("t", t["t"] + s), clock=lambda: t["t"])
        self.assertEqual(idx, 1)
        self.assertTrue(dead.released)

    def test_no_camera_gives_none_after_telling_the_status(self):
        cv, _ = self.fake_cv2({})
        statuses = []
        cap, idx = cw.open_camera(cv, status=lambda *a: statuses.append(a), sleep=lambda s: None, tries=2)
        self.assertEqual((cap, idx), (None, -1))
        self.assertEqual(statuses[0][0], "starting")

    def test_without_the_avfoundation_constant_it_still_opens(self):
        cap = self.Cap()
        cv = SimpleNamespace(VideoCapture=lambda idx: cap)                # an OpenCV build without CAP_AVFOUNDATION
        self.assertEqual(cw.open_camera(cv, sleep=lambda s: None), (cap, 0))


class _Tracker:
    def __init__(self, *hands):
        self.hands, self.calls, self.closed = list(hands), [], False

    def detect(self, rgb, ts):
        self.calls.append(ts)
        return self.hands.pop(0) if self.hands else []

    def close(self):
        self.closed = True


@needs_cv2
class TestWorkerStep(_Tmp):

    def setUp(self):
        super().setUp()
        self.raw = np.zeros((480, 640, 3), np.uint8)

    def worker(self, tracker=None, alive=lambda pid: True, clock=None):
        from gesture_classify import classify_gesture
        w = cw.Worker(cv2, SimpleNamespace(read=lambda: (True, self.raw), release=lambda: None), classify_gesture,
                      self.files, parent_pid=7, clock=clock or time.time, alive=alive)
        w.set_tracker(tracker)
        return w

    def state(self):
        return json.loads(self.files.gesture.read_text())

    def test_a_fist_is_written_for_the_watcher(self):
        w = self.worker(_Tracker([_hand3("....")]))
        self.assertTrue(w.step(self.raw, 100.0))
        st = self.state()
        self.assertEqual((st["gesture"], st["hand"], st["gesture2"]), ("fist", True, None))
        self.assertAlmostEqual(st["ts"], 100.0)
        self.assertIn("x", st)
        self.assertIn("y", st)

    def test_two_hands_report_both_shapes(self):
        w = self.worker(_Tracker([_hand3("...."), _hand3("UUUU")]))
        w.step(self.raw, 100.0)
        st = self.state()
        self.assertEqual((st["gesture"], st["gesture2"]), ("fist", "open_hand"))

    def test_no_hand_is_written_as_no_hand(self):
        w = self.worker(_Tracker([]))
        w.step(self.raw, 100.0)
        st = self.state()
        self.assertEqual((st["gesture"], st["hand"]), (None, False))

    def test_the_picture_is_mirrored_and_turned_to_rgb_before_the_model_sees_it(self):
        seen = []

        class T:
            def detect(self_, rgb, ts):
                seen.append(rgb.copy())
                return []
        self.raw[:, :10] = (0, 0, 255)                         # a red strip on the camera's left edge (BGR)
        self.worker(T()).step(self.raw, 100.0)
        self.assertEqual(tuple(int(v) for v in seen[0][0, -1]), (255, 0, 0))     # mirrored → on the right; RGB, not BGR
        self.assertEqual(tuple(int(v) for v in seen[0][0, 0]), (0, 0, 0))

    def test_a_detector_that_throws_on_one_picture_does_not_stop_the_camera(self):
        class T:
            def detect(self_, rgb, ts):
                raise RuntimeError("boom")
        self.assertTrue(self.worker(T()).step(self.raw, 100.0))

    def test_before_the_model_is_ready_it_still_writes_state_and_says_loading(self):
        w = self.worker(None)
        w.step(self.raw, 100.0)
        self.assertFalse(self.state()["hand"])
        self.assertEqual(json.loads(self.files.status.read_text())["phase"], "model")

    def test_status_reports_ready_with_the_numbers_the_self_check_uses(self):
        w = self.worker(_Tracker([_hand3("....")]))
        w.step(self.raw, 100.0)
        st = json.loads(self.files.status.read_text())
        self.assertEqual((st["phase"], st["size"], st["headless"], st["model_ready"]), ("ready", [640, 480], True, True))
        self.assertEqual(st["hands_seen"], 1)
        self.assertEqual(st["last_gesture"], "fist")
        self.assertEqual(st["frames"], 1)

    def test_a_model_that_failed_is_an_error_status(self):
        w = self.worker(None)
        w.model_error = "the model is broken"
        w.step(self.raw, 100.0)
        st = json.loads(self.files.status.read_text())
        self.assertEqual((st["phase"], st["msg"]), ("error", "the model is broken"))

    def test_the_kill_file_stops_it_and_is_removed(self):
        self.files.kill.write_text("kill")
        self.assertFalse(self.worker(_Tracker()).step(self.raw, 100.0))
        self.assertFalse(self.files.kill.exists())

    def test_it_stops_when_the_app_that_started_it_is_gone(self):
        self.assertFalse(self.worker(_Tracker(), alive=lambda pid: False).step(self.raw, 100.0))

    def test_the_setup_page_gets_a_preview_only_while_it_asks_for_one(self):
        w = self.worker(_Tracker([_hand3("....")], [_hand3("....")]))
        w.step(self.raw, 100.0)
        self.assertFalse(self.files.preview.exists())
        self.files.preview_flag.write_text("1")
        w.step(self.raw, 101.0)
        self.assertTrue(self.files.preview.exists())
        img = cv2.imdecode(np.frombuffer(self.files.preview.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (360, 480))

    def test_with_nobody_there_it_looks_half_as_often(self):
        tr = _Tracker()
        w = self.worker(tr)
        w.last_hand_at = 0.0
        for i in range(10):
            w.step(self.raw, 100.0 + i * 0.04)
        self.assertEqual(len(tr.calls), 5)
        self.assertFalse(self.state()["hand"])                            # …and still says "no hand" while resting

    def test_the_frame_for_who_is_this_is_saved(self):
        self.worker(_Tracker()).step(self.raw, 100.0)
        self.assertTrue(self.files.frame.exists())

    def test_hand_check_recording_logs_landmarks_and_the_label(self):
        self.files.rec_ctl.write_text(json.dumps({"id": "fist:1", "until": 1e12}))
        w = self.worker(_Tracker([_hand3("....")], []))
        w.step(self.raw, 100.0)
        w.step(self.raw, 100.5)
        rows = [json.loads(l) for l in self.files.rec_out.read_text().splitlines()]
        self.assertEqual([r["label"] for r in rows], ["fist", None])
        self.assertEqual(len(rows[0]["lm"]), 21)
        self.assertEqual(len(rows[0]["lm"][0]), 3)
        self.assertIsNone(rows[1]["lm"])
        self.assertEqual(rows[0]["id"], "fist:1")

    def test_recording_stops_when_its_time_is_up(self):
        self.files.rec_ctl.write_text(json.dumps({"id": "fist:1", "until": 50.0}))
        self.worker(_Tracker([_hand3("....")])).step(self.raw, 100.0)
        self.assertFalse(self.files.rec_out.exists())

    def test_run_gives_up_after_six_seconds_without_pictures(self):
        t = {"t": 0.0}
        cap = SimpleNamespace(read=lambda: (False, None), release=lambda: None)
        w = cw.Worker(cv2, cap, lambda lm: (None, 0.5, 0.5), self.files, clock=lambda: t["t"])
        why = w.run(sleep=lambda s: t.__setitem__("t", t["t"] + 0.5))
        self.assertEqual(why, "no-pictures")
        self.assertEqual(json.loads(self.files.status.read_text())["phase"], "error")

    def test_run_for_a_while_then_clean_up_the_files(self):
        tr = _Tracker()
        w = self.worker(tr)
        self.assertEqual(w.run(max_seconds=0.3), "time")
        self.assertTrue(self.files.gesture.exists())
        w.cleanup()
        self.assertFalse(self.files.gesture.exists() or self.files.status.exists() or self.files.frame.exists())
        self.assertTrue(tr.closed)


class TestTrackerTimes(unittest.TestCase):

    def test_detection_times_never_go_backwards_for_mediapipe(self):
        t = cw.Tracker.__new__(cw.Tracker)
        t._last_ts = 0
        got = []
        t._mp = SimpleNamespace(Image=lambda **k: None, ImageFormat=SimpleNamespace(SRGB=1))
        t._lm = SimpleNamespace(detect_for_video=lambda img, ts: got.append(ts) or SimpleNamespace(hand_landmarks=[]))
        for ts in (1000, 1000, 999, 1005):
            t.detect(None, ts)
        self.assertEqual(got, [1000, 1001, 1002, 1005])


class TestModelBytes(_Tmp):

    def test_the_apps_own_copy_is_used_when_there_is_one(self):
        m = self.tmp / "m.task"
        m.write_bytes(b"abc" * 10)
        self.assertEqual(cw.load_model_bytes(find=lambda: m), b"abc" * 10)

    def test_otherwise_it_is_downloaded_once_with_a_message(self):
        said = []

        def fake_dl(url, to):
            Path(to).parent.mkdir(parents=True, exist_ok=True)
            Path(to).write_bytes(b"m" * 1_200_000)
        data = cw.load_model_bytes(status=lambda *a: said.append(a), find=lambda: None, download=fake_dl, support=self.tmp)
        self.assertEqual(len(data), 1_200_000)
        self.assertIn("Downloading", said[0][1])
        self.assertTrue(cw.MODEL_URL.startswith("https://storage.googleapis.com/mediapipe-models/"))

    def test_a_cut_short_download_is_an_error_not_a_silent_failure(self):
        with self.assertRaises(RuntimeError):
            cw.load_model_bytes(find=lambda: None, download=lambda u, t: Path(t).write_bytes(b"x"), support=self.tmp)


@needs_cv2
class TestFileCapture(_Tmp):

    def test_a_still_picture_stands_in_for_a_camera(self):
        pic = self.tmp / "a.png"
        cv2.imwrite(str(pic), np.full((60, 80, 3), 7, np.uint8))
        cap = cw.FileCapture(cv2, str(pic))
        self.assertTrue(cap.isOpened())
        ok, frame = cap.read()
        self.assertTrue(ok)
        self.assertEqual(frame.shape, (60, 80, 3))
        frame[:] = 0                                                     # a changed copy must not change the next one
        self.assertEqual(int(cap.read()[1][0, 0, 0]), 7)
        self.assertTrue(cap.set(1, 2))
        cap.release()

    def test_a_missing_file_is_not_opened(self):
        self.assertFalse(cw.FileCapture(cv2, str(self.tmp / "nope.png")).isOpened() and True)


@needs_cv2
class TestMainWithoutACamera(_Tmp):
    """cw.main() as the camera process runs it, with the parts that need a Mac swapped out."""

    def run_main(self, argv, **patches):
        real = cw.Files
        stack = [patch.object(cw, "Files", lambda: real(self.tmp))] + [patch.object(cw, k, v) for k, v in patches.items()]
        out = StringIO()
        for p in stack:
            p.start()
        try:
            with redirect_stdout(out):
                code = cw.main(argv)
        finally:
            for p in reversed(stack):
                p.stop()
        return code, out.getvalue()

    def status(self):
        return json.loads(self.files.status.read_text())

    def test_it_waits_for_the_permission_and_stops_if_it_is_never_given(self):
        code, _ = self.run_main(["--camera-worker"], wait_for_camera_permission=lambda *a, **k: False)
        self.assertEqual(code, 1)
        self.assertEqual(self.status()["phase"], "starting")

    def test_no_camera_is_an_error_the_page_can_show(self):
        code, out = self.run_main(["--camera-worker"], wait_for_camera_permission=lambda *a, **k: True,
                                  open_camera=lambda *a, **k: (None, -1))
        self.assertEqual(code, 1)
        self.assertEqual(self.status()["phase"], "error")
        self.assertIn("No camera", self.status()["msg"])

    def test_a_second_camera_process_steps_aside(self):
        self.files.frame.write_bytes(b"x")
        code, out = self.run_main(["--camera-worker"])
        self.assertEqual(code, 0)
        self.assertIn("already running", out)

    def test_a_bad_parent_argument_is_ignored_not_a_crash(self):
        code, _ = self.run_main(["--camera-worker", "--parent", "abc"], wait_for_camera_permission=lambda *a, **k: False)
        self.assertEqual(code, 1)

    def test_the_test_picture_runs_the_whole_loop_with_a_stand_in_model(self):
        pic = self.tmp / "blank.png"
        cv2.imwrite(str(pic), np.zeros((480, 640, 3), np.uint8))
        tracker = _Tracker()
        code, out = self.run_main(["--camera-worker", "--source", str(pic), "--max-seconds", "1.2"],
                                  Tracker=lambda data: tracker, load_model_bytes=lambda status=None: b"x")
        self.assertEqual(code, 0)
        self.assertIn("stopped: time", out)
        self.assertIn("Hand model ready", out)
        self.assertGreater(len(tracker.calls), 3)                        # pictures went through the model
        self.assertTrue(tracker.closed)


@needs_cv2
class TestWholePipelineWithRealMediaPipe(_Tmp):
    """The camera process on a still picture with the real hand model: skipped where MediaPipe or the model isn't there."""

    def test_a_blank_picture_runs_clean_and_reports_no_hand(self):
        try:
            import mediapipe  # noqa: F401
        except Exception:
            self.skipTest("MediaPipe isn't installed")
        model = paths.find_model()
        if model is None:
            self.skipTest("the hand model isn't downloaded")
        pic = self.tmp / "blank.png"
        cv2.imwrite(str(pic), np.zeros((480, 640, 3), np.uint8))
        real = cw.Files
        seen = []

        class Spy(cw.Worker):
            def cleanup(self_):
                seen.append((self_.tracker is not None, self_.frames, self_.hands_seen, self_.model_error))
                super().cleanup()
        out = StringIO()
        with patch.object(cw, "Files", lambda: real(self.tmp)), patch.object(cw, "Worker", Spy), redirect_stdout(out):
            code = cw.main(["--camera-worker", "--source", str(pic), "--max-seconds", "10"])
        self.assertEqual(code, 0)
        self.assertEqual(seen[0][3], "")                                  # the model started without an error
        self.assertTrue(seen[0][0])
        self.assertGreater(seen[0][1], 5)
        self.assertEqual(seen[0][2], 0)                                   # a black picture has no hand


# ── the on-screen sign ────────────────────────────────────────────────────────

class TestBadgeLines(unittest.TestCase):

    @staticmethod
    def snap(**kw):
        base = {"on": True, "phase": "ready", "message": "", "learning": False, "mode": "command", "moving": False,
                "state": "idle", "target_name": "", "action_text": "", "progress": 0.0,
                "last": {"text": "", "ts": 0.0, "name": ""}}
        base.update(kw)
        return base

    def test_the_states_a_person_sees(self):
        self.assertEqual(overlay.badge_lines(self.snap(), 10)[:2], ("ok", "Gestures on"))
        self.assertEqual(overlay.badge_lines(self.snap(phase="starting", message="Waiting for the camera…"), 10)[:3],
                         ("warn", "Starting gestures…", "Waiting for the camera…"))
        self.assertEqual(overlay.badge_lines(self.snap(phase="error", message="No camera"), 10)[:3],
                         ("fail", "Gestures need attention", "No camera"))
        self.assertEqual(overlay.badge_lines(self.snap(on=False, phase="off"), 10)[1], "Gestures off")
        self.assertEqual(overlay.badge_lines(self.snap(learning=True), 10)[0], "purple")
        s = overlay.badge_lines(self.snap(state="scanning", target_name="Fist", action_text="Mute / unmute", progress=0.5), 10)
        self.assertEqual(s, ("accent", "Fist", "Scanning… → Mute / unmute", 0.5))

    def test_what_just_ran_shows_for_a_moment(self):
        last = {"text": "Volume 50%", "ts": 100.0, "name": "Thumbs up"}
        self.assertEqual(overlay.badge_lines(self.snap(last=last), 101.0), ("ok", "Volume 50%", "Thumbs up · done", 1.0))
        self.assertEqual(overlay.badge_lines(self.snap(last=last), 110.0)[1], "Gestures on")

    def test_a_long_message_is_cut_for_the_small_line(self):
        self.assertLessEqual(len(overlay.badge_lines(self.snap(phase="error", message="x" * 200), 1)[2]), 64)

    def test_it_says_the_same_as_the_windows_badge_while_things_are_working(self):
        try:
            import gesture_badge
        except Exception:
            self.skipTest("tkinter isn't available")
        names = {"ok": gesture_badge.OK, "accent": gesture_badge.ACCENT, "purple": gesture_badge.PURPLE,
                 "warn": gesture_badge.WARN, "fail": gesture_badge.FAIL}
        self.assertEqual(overlay.FIRED_FOR, gesture_badge.FIRED_FOR)
        for kw in ({}, {"learning": True}, {"mode": "cursor"}, {"mode": "cursor", "moving": True},
                   {"state": "scanning", "target_name": "Fist", "action_text": "Mute", "progress": 0.4},
                   {"state": "scanning", "target_name": "Fist", "action_text": "", "progress": 0.4},
                   {"state": "settling"}, {"state": "done", "target_name": "Fist"}, {"state": "done"},
                   {"state": "unsure"},
                   {"last": {"text": "Opening Gmail", "ts": 99.5, "name": "Call me"}},
                   {"last": {"text": "Volume 50%", "ts": 99.5, "name": ""}}):
            s = self.snap(**kw)
            win = gesture_badge.GestureBadge._lines(None, s, 100.0)
            mine = overlay.badge_lines(s, 100.0)
            self.assertEqual((names[mine[0]],) + tuple(mine[1:]), tuple(win), kw)


class TestOverlayDrawing(unittest.TestCase):

    READY = {"on": True, "phase": "ready", "message": "", "last": {}, "state": "idle"}

    def test_it_builds_shows_and_hides_without_error(self):
        ak = MagicMock()
        ov = overlay.Overlay(MagicMock())
        with Sys(appkit=ak):
            ov.update(dict(self.READY), now=10.0)
            self.assertFalse(ov._broken)
            panel = ak.NSPanel.alloc.return_value.initWithContentRect_styleMask_backing_defer_.return_value
            panel.orderFrontRegardless.assert_called()
            panel.setIgnoresMouseEvents_.assert_called_with(True)         # never blocks a click underneath
            ov.update({"on": False, "phase": "off", "last": {}}, now=11.0)
            panel.orderOut_.assert_called()

    def test_it_asks_the_service_when_not_given_a_snapshot(self):
        svc = MagicMock()
        svc.snapshot.return_value = dict(self.READY)
        ov = overlay.Overlay(svc)
        with Sys(appkit=MagicMock()):
            ov.update(now=10.0)
        svc.snapshot.assert_called_once()
        self.assertFalse(ov._broken)

    def test_it_grows_to_two_lines_while_something_is_happening_and_shrinks_back(self):
        ov = overlay.Overlay(MagicMock())
        busy = dict(self.READY, state="scanning", target_name="Fist", action_text="Mute", progress=0.3)
        with Sys(appkit=MagicMock()):
            ov.update(dict(self.READY), now=10.0)
            self.assertEqual(ov._h, overlay.H1)
            ov.update(busy, now=11.0)
            self.assertEqual(ov._h, overlay.H2)
            ov.update(dict(self.READY), now=11.5)                          # a moment of calm isn't enough yet
            self.assertEqual(ov._h, overlay.H2)
            ov.update(dict(self.READY), now=13.0)
            self.assertEqual(ov._h, overlay.H1)

    def test_if_appkit_fails_it_gives_up_quietly(self):
        ak = MagicMock()
        ak.NSPanel.alloc.side_effect = RuntimeError("no window server")
        ov = overlay.Overlay(MagicMock())
        with Sys(appkit=ak):
            ov.update(dict(self.READY), now=1.0)
            ov.update(dict(self.READY), now=2.0)
        self.assertTrue(ov._broken)

    def test_without_appkit_it_does_nothing(self):
        ov = overlay.Overlay(MagicMock())
        with Sys():
            ov.update(dict(self.READY), now=1.0)
        self.assertTrue(ov._broken)


# ── setup & self-check ────────────────────────────────────────────────────────

class _MacCatalog(unittest.TestCase):
    """The catalog as it is on a Mac (the tests may be running on Windows)."""

    def setUp(self):
        quick = cat.quick_for(True)
        self._cp = [patch.object(cat, "QUICK", quick), patch.object(cat, "QUICK_BY_ID", {q["id"]: q for q in quick})]
        for p in self._cp:
            p.start()
        checks._manual.clear()
        checks._manual_notes.clear()

    def tearDown(self):
        for p in self._cp:
            p.stop()
        checks._manual.clear()
        checks._manual_notes.clear()


class TestChecks(_MacCatalog, _Tmp):

    def setUp(self):
        _MacCatalog.setUp(self)
        _Tmp.setUp(self)

    def tearDown(self):
        _Tmp.tearDown(self)
        _MacCatalog.tearDown(self)

    @staticmethod
    def results(**sysargs):
        with Sys(**sysargs):
            return {r.id: r for r in checks.run_all()}

    def test_all_good(self):
        r = self.results(av=FakeAV(video=3), appsvc=FakeAppServices(True), quartz=FakeQuartz(screen_ok=True))
        for k in ("camera", "accessibility", "screen"):
            self.assertEqual(r[k].status, "ok", k)

    def test_camera_never_asked_offers_the_ask_button(self):
        r = self.results(av=FakeAV(video=0))["camera"]
        self.assertEqual(r.status, "todo")
        ids = [a["id"] for a in r.actions]
        self.assertEqual(ids, ["request:camera", "settings:camera"])
        self.assertIn("press OK", r.fix)

    def test_camera_switched_off_points_at_settings_not_at_asking(self):
        r = self.results(av=FakeAV(video=2))["camera"]
        self.assertEqual(r.status, "todo")
        self.assertEqual([a["id"] for a in r.actions], ["settings:camera"])
        self.assertIn("switch it ON", r.fix)

    def test_camera_blocked_by_a_restriction_says_so(self):
        r = self.results(av=FakeAV(video=1))["camera"]
        self.assertIn("restriction", r.fix)

    def test_accessibility_off_names_the_app_and_the_settings_page(self):
        with patch.object(permissions, "host_name", lambda: "GIL"):
            r = self.results(appsvc=FakeAppServices(False))["accessibility"]
        self.assertEqual(r.status, "todo")
        self.assertIn("GIL", r.fix)
        self.assertIn("Accessibility", r.fix)

    def test_screen_recording_is_optional(self):
        r = self.results(quartz=FakeQuartz(screen_ok=False))["screen"]
        self.assertEqual(r.status, "warn")
        self.assertIn("still work", r.detail)

    def test_a_permission_that_cannot_be_read_is_not_called_a_failure(self):
        r = self.results()["camera"]                                      # no AVFoundation at all
        self.assertIn(r.status, ("info", "warn"))
        self.assertTrue(r.fix)

    def test_a_too_old_macos_is_a_failure_with_the_reason(self):
        with patch.object(checks.sysinfo, "macos_version", lambda: "10.14.6"):
            r = self.results()["mac"]
        self.assertEqual(r.status, "fail")
        self.assertIn("Big Sur", r.fix)

    def test_camera_live_follows_the_workers_status_file(self):
        now = 1000.0
        self.assertEqual(checks.check_camera_live(self.files, now).status, "todo")          # no file
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 999, "frames": 50, "size": [640, 480],
                                                  "fps": 24.1, "camera_index": 0})
        r = checks.check_camera_live(self.files, now)
        self.assertEqual(r.status, "ok")
        self.assertIn("640×480", r.detail)
        self.files.write_json(self.files.status, {"phase": "error", "msg": "No camera found", "ts": 999})
        r = checks.check_camera_live(self.files, now)
        self.assertEqual((r.status, r.detail), ("fail", "No camera found"))
        self.assertIn("FaceTime", r.fix)
        self.files.write_json(self.files.status, {"phase": "permission", "msg": "Waiting for you", "ts": 999})
        self.assertEqual(checks.check_camera_live(self.files, now).status, "todo")
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 900, "frames": 50})
        self.assertEqual(checks.check_camera_live(self.files, now).status, "todo")          # stale
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 999, "frames": 1})
        self.assertEqual(checks.check_camera_live(self.files, now).detail, "Starting the camera…")

    def test_hand_check_distinguishes_no_hand_a_hand_now_and_a_hand_earlier(self):
        now = 1000.0
        self.assertEqual(checks.check_hand(self.files, now).status, "info")                  # camera not started
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 999, "model_ready": False})
        self.assertEqual(checks.check_hand(self.files, now).status, "todo")
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 999, "model_ready": True, "hands_seen": 0})
        self.assertEqual(checks.check_hand(self.files, now).status, "todo")
        self.files.write_json(self.files.gesture, {"hand": True, "gesture": "fist", "ts": 999.5})
        r = checks.check_hand(self.files, now)
        self.assertEqual(r.status, "ok")
        self.assertIn("fist", r.detail)
        self.files.write_json(self.files.gesture, {"hand": False, "ts": 999.5})
        self.files.write_json(self.files.status, {"phase": "ready", "ts": 999, "model_ready": True, "hands_seen": 12})
        self.assertEqual(checks.check_hand(self.files, now).status, "ok")

    def test_actions_get_a_try_button_and_remember_what_the_user_said(self):
        vol = (0, "output volume:40, input volume:1, alert volume:1, output muted:false", "")
        with Sys(run={"osascript": vol}):
            self.assertEqual(checks.api_do("try:volume_up"), {"ok": True, "message": "Volume 50%"})
            checks.api_mark("try:volume_up", False)
            rows = {r.id: r for r in checks.check_actions()}
        self.assertEqual(rows["act_volume_up"].status, "fail")
        self.assertIn("Volume 50%", rows["act_volume_up"].detail)
        self.assertEqual(rows["act_volume_down"].status, "info")
        self.assertIn("lock", rows["act_lock_screen"].actions[0]["confirm"].lower())      # locking asks first
        self.assertEqual(rows["act_volume_up"].actions[0]["confirm"], "")
        checks.api_mark("try:volume_up", True)
        self.assertEqual({r.id: r for r in checks.check_actions()}["act_volume_up"].status, "ok")

    def test_only_what_this_mac_can_do_is_listed(self):
        ids = {r.id for r in checks.check_actions()}
        self.assertNotIn("act_dnd_toggle", ids)
        self.assertNotIn("act_open_chat", ids)
        self.assertNotIn("act_gestures_off", ids)                          # turning gestures off isn't tried from here
        self.assertTrue({"act_volume_up", "act_screenshot", "act_lock_screen", "act_play_pause"} <= ids)

    def test_the_try_button_cannot_run_anything_else(self):
        for bad in ("try:gestures_off", "try:rm -rf", "nothing:x", "try:", "try:dnd_toggle", "", "try"):
            self.assertFalse(checks.api_do(bad)["ok"], bad)

    def test_buttons_ask_open_and_start(self):
        av = FakeAV(video=0)
        with Sys(av=av) as s:
            self.assertEqual(checks.api_do("request:camera")["state"], "not_asked")
            self.assertTrue(checks.api_do("settings:accessibility")["ok"])
        self.assertEqual(av.requested, ["vide"])
        self.assertIn("Privacy_Accessibility", s.ran("open")[0][1])
        fake = MagicMock()
        fake.start.return_value = "Gesture detection is on."
        fake.is_on.return_value = True
        with patch.object(svc_mod, "get", return_value=fake),                 patch.object(checks, "camera_comes_up", return_value={"ok": True, "message": "The camera is on and pictures are arriving."}):
            self.assertIn("pictures are arriving", checks.api_do("gestures:on")["message"])
            checks.api_do("gestures:off")
        fake.start.assert_called_once()
        fake.stop.assert_called_once()

    def test_a_button_that_blows_up_says_so_instead_of_crashing(self):
        with patch.object(permissions, "request", side_effect=RuntimeError("kaput")):
            r = checks.api_do("request:camera")
        self.assertFalse(r["ok"])
        self.assertIn("kaput", r["message"])

    def test_a_check_that_blows_up_becomes_a_failure_not_a_crash(self):
        checks.register("boom", "Test", lambda: 1 / 0, 999)
        try:
            with Sys():
                r = {x.id: x for x in checks.run_all()}
            self.assertEqual(r["boom"].status, "fail")
        finally:
            checks._CHECKS[:] = [c for c in checks._CHECKS if c[1] != "boom"]

    def test_features_can_register_their_own_setup_step(self):
        checks.register("demo", "Demo", lambda: checks.Result("demo", "Demo", "Demo thing", "todo", "needs x", "do y"), 998)
        checks.register_action("demo", lambda arg: {"ok": True, "message": "did " + arg})
        try:
            with Sys():
                txt = checks.report_text()
            self.assertIn("== Demo ==", txt)
            self.assertIn("what to do: do y", txt)
            self.assertEqual(checks.api_do("demo:thing"), {"ok": True, "message": "did thing"})
        finally:
            checks._CHECKS[:] = [c for c in checks._CHECKS if c[1] != "demo"]
            checks._DOERS.pop("demo", None)

    def test_the_report_is_plain_text_a_person_can_paste(self):
        with Sys(av=FakeAV(video=2), appsvc=FakeAppServices(True), quartz=FakeQuartz()):
            txt = checks.report_text(include_log=False)
        for needle in ("G.I.L. for Mac — self-check report", "Mac: macOS", "== Permissions ==", "[TODO] Camera",
                       "what to do:", "Summary:"):
            self.assertIn(needle, txt)
        self.assertNotIn("last lines of the log", txt)

    def test_the_report_ends_with_the_log_tail(self):
        log = self.tmp / "gil.log"
        log.write_text("\n".join(f"line {i}" for i in range(100)), encoding="utf-8")
        with Sys(), patch.dict(os.environ, {"GIL_LOG_DIR": str(self.tmp)}):
            txt = checks.report_text()
        self.assertIn("line 99", txt)
        self.assertNotIn("line 50\n", txt)
        with Sys(), patch.dict(os.environ, {"GIL_LOG_DIR": str(self.tmp / "none")}):
            self.assertIn("(no log yet)", checks.report_text())

    def test_the_page_calls_exist_and_the_page_file_is_there(self):
        self.assertEqual(set(checks.api()), {"mac_state", "mac_do", "mac_mark", "mac_report", "mac_send_report"})
        self.assertTrue(checks.PAGE.is_file())
        html = checks.PAGE.read_text(encoding="utf-8")
        for call in checks.api():
            self.assertIn(call, html, call)
        self.assertEqual(set(checks.pages()), {"/check", "/setup-check"})

    def test_every_button_the_checks_can_offer_is_one_the_server_understands(self):
        with Sys(av=FakeAV(video=0)):
            offered = {a["id"] for r in checks.run_all() for a in r.actions}
        self.assertTrue(offered)
        for action in offered:
            self.assertIn(action.partition(":")[0], checks._DOERS, action)


# ── the self-check command ────────────────────────────────────────────────────

class TestCli(_MacCatalog):

    def run_cli(self, argv, results=None, **extra):
        stack = [patch.object(paths, "setup_environment", lambda: {}),
                 patch.object(checks.sysinfo, "macos_version", lambda: "14.5")]     # (a real Mac reads a file for this)
        if results is not None:
            stack.append(patch.object(checks, "run_all", return_value=results))
        stack += [patch.object(checks, k, v) for k, v in extra.items()]
        out = StringIO()
        for p in stack:
            p.start()
        try:
            with Sys(av=FakeAV(video=3), appsvc=FakeAppServices(True), quartz=FakeQuartz()), redirect_stdout(out):
                code = cli.main(argv)
        finally:
            for p in reversed(stack):
                p.stop()
        return code, out.getvalue()

    def test_version(self):
        code, out = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("G.I.L. for Mac", out)

    def test_the_report_is_printed_saved_and_the_exit_code_says_if_anything_is_broken(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            out_file = tmp / "r.txt"
            bad = [checks.Result("camera_live", "Hand detection", "Camera works", "fail", "No camera found")]
            code, out = self.run_cli(["--self-check", "--out", str(out_file)], bad)
            self.assertEqual(code, 1)
            self.assertIn("self-check report", out)
            self.assertIn("saved to", out)
            self.assertIn("No camera found", out_file.read_text(encoding="utf-8"))
            code, _ = self.run_cli(["--self-check", "--out", str(out_file), "--allow-no-camera"], bad)
            self.assertEqual(code, 0)                                      # a build machine has no camera: not a failure
            other = [checks.Result("app", "Your Mac", "The app's parts", "fail", "missing")]
            code, _ = self.run_cli(["--self-check", "--out", str(out_file), "--allow-no-camera"], other)
            self.assertEqual(code, 1)                                      # …but a broken app still is
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_save_writes_nothing(self):
        with patch("builtins.open", side_effect=AssertionError("must not write")):
            code, out = self.run_cli(["--self-check", "--no-save"], [checks.Result("mac", "Your Mac", "Mac", "ok")])
        self.assertEqual(code, 0)
        self.assertNotIn("saved to", out)

    def test_by_default_the_report_goes_on_the_desktop(self):
        saved = []

        class FakeFile:
            def __enter__(self_):
                return self_

            def __exit__(self_, *a):
                return False

            def write(self_, text):
                saved.append(text)
        with patch("builtins.open", lambda path, *a, **k: saved.append(("path", path)) or FakeFile()):
            self.run_cli(["--self-check"], [checks.Result("mac", "Your Mac", "Mac", "ok")])
        self.assertTrue(any(isinstance(s, tuple) and str(s[1]).endswith(os.path.join("Desktop", "GIL-report.txt")) for s in saved))

    def test_with_seconds_it_turns_the_camera_on_and_off_around_the_check(self):
        fake = MagicMock()
        fake.start.return_value = "on"
        fake.stop.return_value = "off"
        with patch("gesture_service.get", return_value=fake), patch("time.sleep", lambda s: None):
            code, out = self.run_cli(["--self-check", "--seconds", "3", "--no-save"],
                                     [checks.Result("mac", "Your Mac", "Mac", "ok")],
                                     check_camera_live=lambda: checks.Result("camera_live", "H", "Camera works", "ok"))
        self.assertEqual(code, 0)
        fake.start.assert_called_once()
        fake.stop.assert_called_once()


class TestFaceTestCommand(unittest.TestCase):
    """`G.I.L --face-test picture.jpg`: the whole face path with a picture standing in for the camera. Here the two
    networks are replaced by a fake that "finds" one face; on a real Mac the workflow runs it with the real ones."""

    def setUp(self):
        import numpy as np
        import cv2
        import face_id
        self.np, self.face_id = np, face_id
        self.tmp = Path(tempfile.mkdtemp())
        self.picture = self.tmp / "p.jpg"
        cv2.imwrite(str(self.picture), np.full((120, 160, 3), 90, np.uint8))
        vec = np.random.RandomState(1).randn(512)
        outer = self

        class Face:
            bbox = np.array([20.0, 20.0, 100.0, 100.0])
            embedding = vec / np.linalg.norm(vec)

        class Faces:
            found = [Face()]

            def get(self, img, max_num=0):
                return list(Faces.found)
        self.Faces = Faces
        self.patches = [patch.object(face_id, "FACE_DB", self.tmp / "face_db"),
                        patch.object(face_id, "EMBED_FILE", self.tmp / "face_embeddings.json"),
                        patch.object(face_id, "_app", Faces()),
                        patch("mac.faceonnx.download_models", lambda progress=None, *a, **k: (True, "The face model is ready.")),
                        patch("mac.faceonnx.FaceAnalysis", lambda *a, **k: Faces()),
                        patch.object(paths, "setup_environment", lambda: {})]
        for pp in self.patches:
            pp.start()

    def tearDown(self):
        for pp in reversed(self.patches):
            pp.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_it(self, *extra):
        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["--face-test", str(self.picture), *extra])
        return code, out.getvalue()

    def test_a_face_is_found_registered_and_recognised_again(self):
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertIn("faces found: 1", out)
        self.assertIn("registered: True; recognised again: status=match name=Test Person", out)

    def test_a_picture_without_a_face_fails_plainly(self):
        self.Faces.found = []
        code, out = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("faces found: 0", out)

    def test_a_failed_download_fails_plainly(self):
        with patch("mac.faceonnx.download_models", lambda *a, **k: (False, "no internet")):
            code, out = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("FAILED - no internet", out)

    def test_a_missing_picture_is_an_error_not_a_crash(self):
        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["--face-test", str(self.tmp / "nope.jpg")])
        self.assertEqual(code, 2)

    def test_the_app_routes_the_flag_to_the_command(self):
        from mac import app as mac_app
        with patch.object(cli, "main", return_value=7) as m:
            self.assertEqual(mac_app.main(["--face-test", "x.jpg"]), 7)
        m.assert_called_once()


if __name__ == "__main__":
    unittest.main()
