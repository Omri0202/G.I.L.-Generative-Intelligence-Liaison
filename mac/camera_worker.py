"""
mac/camera_worker.py — the Mac camera process (the counterpart of camera_viewer.py --headless).

It opens the camera (OpenCV's AVFoundation backend), finds the hand with MediaPipe, names the
gesture with the shared classifier (gesture_classify.py) and writes what it sees into small
state files in the temp folder — the same files, in the same format, the shared watcher
(gestures.py) and service (gesture_service.py) already read on Windows.

It runs as its own process, started from the SAME program the user opened (a packaged app has
no `python` to start a script with), by `GIL --camera-worker --parent <pid>`. It quits by itself
when that parent goes away, so it can never hold the camera after G.I.L. is closed.

macOS asks for Camera permission per app, so this process:
  * checks the permission first and says plainly what to click when it is off;
  * triggers macOS's own question the first time, and waits for the answer instead of failing;
  * keeps waiting (and keeps telling the service it is alive) while the user flips the switch.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

DISPLAY_W, DISPLAY_H = 640, 480
PERMISSION_WAIT = 600.0              # keep waiting this long for the user to allow the camera
FRAME_SAVE_EVERY = 0.4
STATUS_EVERY = 1.0
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
             "hand_landmarker/float16/latest/hand_landmarker.task")

_HAND_CONNECTIONS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (0, 9), (9, 10),
                     (10, 11), (11, 12), (0, 13), (13, 14), (14, 15), (15, 16), (0, 17), (17, 18),
                     (18, 19), (19, 20), (5, 9), (9, 13), (13, 17)]
_BGR_ACCENT, _BGR_PURPLE = (221, 196, 88), (250, 139, 167)


class Files:
    """The state files. The names match gesture_service.py / gestures.py / camera_viewer.py exactly
    (a test checks that), so the shared code finds them without knowing it is on a Mac."""

    def __init__(self, base: Path | None = None):
        base = Path(base) if base else Path(tempfile.gettempdir())
        self.base = base
        self.frame = base / "gil_cam_frame.jpg"
        self.gesture = base / "gil_gesture_state.json"
        self.kill = base / "gil_cam_kill.txt"
        self.status = base / "gil_gesture_status.json"
        self.preview = base / "gil_gesture_preview.jpg"
        self.preview_flag = base / "gil_gesture_preview.flag"
        self.rec_ctl = base / "gil_gesture_record.json"
        self.rec_out = base / "gil_gesture_record.jsonl"

    def write_json(self, path: Path, data: dict) -> None:
        try:
            tmp = path.with_name(path.stem + "_tmp" + path.suffix)
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass


# ── small helpers ─────────────────────────────────────────────────────────────

def parent_alive(parent_pid: int, getppid=os.getppid, kill=os.kill) -> bool:
    """Is the program that started us still running? (No parent given = never quit for that.)"""
    if not parent_pid:
        return True
    if getppid() != parent_pid:          # we were adopted by launchd: our parent is gone
        return False
    try:
        kill(parent_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def draw_hand(cv2, frame, lm, second=False) -> None:
    h, w = frame.shape[:2]
    col = _BGR_PURPLE if second else _BGR_ACCENT
    pts = {i: (int(lm[i].x * w), int(lm[i].y * h)) for i in range(21)}
    for a, b in _HAND_CONNECTIONS:
        cv2.line(frame, pts[a], pts[b], col, 2, cv2.LINE_AA)
    for i, pt in pts.items():
        r = 5 if i in (4, 8, 12, 16, 20) else 3
        cv2.circle(frame, pt, r, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(frame, pt, r, col, 1, cv2.LINE_AA)


# ── the hand model ────────────────────────────────────────────────────────────

class Tracker:
    """MediaPipe's HandLandmarker, in video mode. detect(rgb, ts_ms) → a list of hands, each a list of 21 landmarks."""

    def __init__(self, model_bytes: bytes):
        import mediapipe as mp
        from mediapipe.tasks import python as mp_py
        from mediapipe.tasks.python import vision
        self._mp = mp
        opts = vision.HandLandmarkerOptions(
            base_options=mp_py.BaseOptions(model_asset_buffer=model_bytes),   # a buffer, so a path with accents can't break it
            num_hands=2, min_hand_detection_confidence=0.60,
            min_hand_presence_confidence=0.5, min_tracking_confidence=0.5,
            running_mode=vision.RunningMode.VIDEO)
        self._lm = vision.HandLandmarker.create_from_options(opts)
        self._last_ts = 0

    def detect(self, rgb, ts_ms: int):
        self._last_ts = ts_ms = max(ts_ms, self._last_ts + 1)       # MediaPipe needs strictly rising times
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        return self._lm.detect_for_video(img, ts_ms).hand_landmarks

    def close(self) -> None:
        try:
            self._lm.close()
        except Exception:
            pass


def load_model_bytes(status=lambda *a, **k: None, find=None, download=None, support: Path | None = None) -> bytes:
    """The hand model's bytes: the app's own copy, else a copy downloaded once into Application Support."""
    from . import paths
    find = find or paths.find_model
    found = find()
    if found is not None:
        return Path(found).read_bytes()
    dest = (support or Path(os.environ.get("GIL_DATA_DIR") or paths.support_dir())) / paths.MODEL_NAME
    status("model", "Downloading the hand model (8 MB, once)…")
    if download is None:
        import urllib.request

        def download(url, to):
            dest.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(url, to)
    download(MODEL_URL, str(dest))
    data = Path(dest).read_bytes()
    if len(data) < 1_000_000:
        raise RuntimeError("the downloaded hand model is too small — the download was cut short")
    return data


# ── the camera ────────────────────────────────────────────────────────────────

def open_camera(cv2, indexes=(0, 1, 2), tries=6, pause=0.7, status=lambda *a, **k: None,
                sleep=time.sleep, frame_wait=2.0, clock=time.time):
    """Open the first camera that really delivers a picture. Returns (capture, index) or (None, -1).

    Trying a few indexes matters on a Mac: with an iPhone nearby, macOS can offer it (Continuity
    Camera) as camera 0. A camera that "opens" but never sends a picture is skipped."""
    backend = getattr(cv2, "CAP_AVFOUNDATION", None)
    for attempt in range(tries):
        for idx in indexes:
            cap = cv2.VideoCapture(idx, backend) if backend is not None else cv2.VideoCapture(idx)
            if cap is not None and cap.isOpened():
                deadline = clock() + frame_wait
                while clock() < deadline:
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        return cap, idx
                    sleep(0.1)
            if cap is not None:
                cap.release()
        if attempt == 0:
            status("starting", "Waiting for the camera…")
        sleep(pause)
    return None, -1


def wait_for_camera_permission(perm, status, files: Files, parent_pid=0, sleep=time.sleep,
                               clock=time.time, timeout=PERMISSION_WAIT, alive=parent_alive) -> bool:
    """True once macOS lets this app use the camera. While it doesn't, the status says exactly what to do."""
    state = perm.camera_status()
    if state in (perm.GRANTED, perm.UNKNOWN):
        return True
    if state == perm.NOT_ASKED:
        perm.request_camera()
    deadline = clock() + timeout
    while clock() < deadline:
        state = perm.camera_status()
        if state in (perm.GRANTED, perm.UNKNOWN):
            return True
        if files.kill.exists() or not alive(parent_pid):
            return False
        if state in (perm.DENIED, perm.RESTRICTED):
            status("permission", perm.fix_text("camera", state), permission="denied")
        else:
            status("permission", "Waiting for you to press OK on the camera question…", permission="asking")
        sleep(1.0)
    status("error", "The camera is switched off for this app. " + perm.fix_text("camera", perm.DENIED))
    return False


# ── the loop ──────────────────────────────────────────────────────────────────

class Worker:
    """One camera, one hand model, the state files. `step()` handles one picture."""

    def __init__(self, cv2, cap, classify, files: Files, parent_pid: int = 0, camera_index: int = 0,
                 clock=time.time, alive=parent_alive):
        self.cv2, self.cap, self.classify, self.files = cv2, cap, classify, files
        self.parent_pid, self.camera_index, self.clock, self._alive = parent_pid, camera_index, clock, alive
        self.tracker = None
        self.model_error = ""
        self._lock = threading.Lock()
        self.frames = 0
        self.hands_seen = 0
        self.started = clock()
        self.last_frame_save = self.last_gesture_save = self.last_pv_check = 0.0
        self.last_status = self.last_parent_check = self.last_preview = 0.0
        self.last_hand_at = clock()
        self.want_preview = False
        self.skip_toggle = False
        self.last_good_read = clock()
        self._rec = {"ctl": None, "checked": 0.0}
        self.size = (0, 0)
        self.last_label = None

    def set_tracker(self, tracker) -> None:
        with self._lock:
            self.tracker = tracker

    # -- status ----------------------------------------------------------------
    def status(self, phase: str, msg: str = "", **extra) -> None:
        data = {"phase": phase, "msg": msg, "pid": os.getpid(), "headless": True, "ts": self.clock(),
                "camera_index": self.camera_index, "frames": self.frames, "hands_seen": self.hands_seen,
                "size": list(self.size), "fps": round(self.frames / max(0.001, self.clock() - self.started), 1),
                "last_gesture": self.last_label, "model_ready": self.tracker is not None}
        data.update(extra)
        self.files.write_json(self.files.status, data)

    # -- one picture -----------------------------------------------------------
    def step(self, raw, now: float) -> bool:
        """Handle one picture. False = time to quit."""
        cv2, f = self.cv2, self.files
        if f.kill.exists():
            try:
                f.kill.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        if now - self.last_parent_check > 1.0:
            self.last_parent_check = now
            if not self._alive(self.parent_pid):
                return False

        self.frames += 1
        self.size = (int(raw.shape[1]), int(raw.shape[0]))
        if now - self.last_pv_check > 0.5:
            self.last_pv_check = now
            try:
                self.want_preview = now - f.preview_flag.stat().st_mtime < 4.0
            except OSError:
                self.want_preview = False

        # nobody in front of the camera: look half as often, and the CPU rests
        if not self.want_preview and now - self.last_hand_at > 3.0:
            self.skip_toggle = not self.skip_toggle
            if self.skip_toggle:
                if now - self.last_gesture_save > 0.1:
                    f.write_json(f.gesture, {"gesture": None, "gesture2": None, "x": 0.5, "y": 0.5,
                                             "hand": False, "ts": now})
                    self.last_gesture_save = now
                self._maybe_status(now)
                return True

        display = cv2.flip(raw, 1)                  # mirrored, like a mirror: right hand on the right
        g1 = g2 = None
        gx = gy = 0.5
        hand_visible = False
        with self._lock:
            tracker = self.tracker
        hands = []
        if tracker is not None:
            try:
                hands = tracker.detect(cv2.cvtColor(display, cv2.COLOR_BGR2RGB), int(now * 1000)) or []
            except Exception as exc:                 # one bad frame must not end the camera
                print("[G.I.L. CAMERA] Detection error: " + str(exc), file=sys.stderr)
                hands = []
        if hands:
            hand_visible = True
            self.last_hand_at = now
            self.hands_seen += 1
            if self.want_preview:
                draw_hand(cv2, display, hands[0])
            g1, gx, gy = self.classify(hands[0])
            if len(hands) > 1:
                if self.want_preview:
                    draw_hand(cv2, display, hands[1], second=True)
                g2, _, _ = self.classify(hands[1])
        self.last_label = g1
        self._record(now, hands[0] if hands else None, g1)
        if hand_visible or now - self.last_gesture_save > 0.1:
            f.write_json(f.gesture, {"gesture": g1, "gesture2": g2, "x": gx, "y": gy,
                                     "hand": hand_visible, "ts": now})
            self.last_gesture_save = now

        if now - self.last_frame_save > FRAME_SAVE_EVERY:           # for "who is this" and the self-check
            try:
                ok, buf = cv2.imencode(".jpg", raw, [cv2.IMWRITE_JPEG_QUALITY, 88])
                if ok:
                    tmp = f.frame.with_name("gil_cam_frame_tmp.jpg")
                    tmp.write_bytes(buf.tobytes())
                    tmp.replace(f.frame)
            except Exception:
                pass
            self.last_frame_save = now

        if self.want_preview and now - self.last_preview > 0.09:    # the setup page's live picture
            self.last_preview = now
            try:
                small = cv2.resize(display, (480, 360), interpolation=cv2.INTER_AREA)
                ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 72])
                if ok:
                    tmp = f.preview.with_name("gil_gesture_preview_tmp.jpg")
                    tmp.write_bytes(buf.tobytes())
                    tmp.replace(f.preview)
            except Exception:
                pass
        self._maybe_status(now)
        return True

    def _maybe_status(self, now: float) -> None:
        if now - self.last_status >= STATUS_EVERY:
            self.last_status = now
            if self.model_error:
                self.status("error", self.model_error)
            elif self.tracker is None:
                self.status("model", "Loading the hand model…")
            else:
                self.status("ready")

    def _record(self, now, lm, label) -> None:
        """While the setup's hand check records a pose, log each picture's landmarks and what we called them."""
        f = self.files
        if now - self._rec["checked"] > 0.1:
            self._rec["checked"] = now
            try:
                self._rec["ctl"] = json.loads(f.rec_ctl.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._rec["ctl"] = None
        ctl = self._rec["ctl"]
        if not ctl or now > float(ctl.get("until", 0)):
            return
        row = {"id": ctl.get("id"), "t": round(now, 3), "label": label,
               "lm": [[round(p.x, 4), round(p.y, 4), round(getattr(p, "z", 0.0), 4)] for p in lm] if lm else None}
        try:
            with open(f.rec_out, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            pass

    # -- the loop --------------------------------------------------------------
    def run(self, max_seconds: float = 0.0, sleep=time.sleep) -> str:
        """Read pictures until told to stop. Returns why it stopped."""
        end = self.clock() + max_seconds if max_seconds else 0.0
        while True:
            if end and self.clock() >= end:
                return "time"
            ok, raw = self.cap.read()
            if not ok or raw is None:
                if self.clock() - self.last_good_read > 6.0:        # opened, but no pictures: let the service start afresh
                    self.status("error", "The camera stopped sending pictures.")
                    return "no-pictures"
                sleep(0.05)
                continue
            self.last_good_read = self.clock()
            if not self.step(raw, self.clock()):
                return "stop"

    def cleanup(self) -> None:
        try:
            self.cap.release()
        except Exception:
            pass
        if self.tracker is not None:
            self.tracker.close()
        for p in (self.files.frame, self.files.gesture, self.files.status, self.files.preview):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


class FileCapture:
    """A video or picture file standing in for a camera (for tests of the whole pipeline). Loops, at ~25 fps."""

    IMAGES = (".png", ".jpg", ".jpeg", ".bmp")

    def __init__(self, cv2, path: str):
        self._cv2, self._path = cv2, path
        self._still = cv2.imread(path) if path.lower().endswith(self.IMAGES) else None
        self._cap = None if self._still is not None else cv2.VideoCapture(path)
        self._next = 0.0

    def isOpened(self):
        return self._still is not None or (self._cap is not None and self._cap.isOpened())

    def set(self, *a):
        return True

    def read(self):
        wait = self._next - time.time()
        if wait > 0:
            time.sleep(wait)
        self._next = time.time() + 0.04
        if self._still is not None:
            return True, self._still.copy()
        ok, frame = self._cap.read()
        if not ok:
            self._cap.set(self._cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self._cap.read()
        return ok, frame

    def release(self):
        if self._cap is not None:
            self._cap.release()


# ── the process ───────────────────────────────────────────────────────────────

def _arg(argv, name, default=""):
    try:
        return argv[argv.index(name) + 1]
    except (ValueError, IndexError):
        return default


def main(argv: list[str]) -> int:
    from . import permissions as perm
    files = Files()
    raw_parent = _arg(argv, "--parent", "0")
    parent_pid = int(raw_parent) if raw_parent.isdigit() else 0
    source = _arg(argv, "--source")
    max_seconds = float(_arg(argv, "--max-seconds", "0") or 0)

    try:                                                    # one camera process is enough; two would fight over it
        if time.time() - files.frame.stat().st_mtime < 1.5:
            print("[G.I.L. CAMERA] Another camera process is already running.")
            return 0
    except OSError:
        pass

    boot = Worker(None, None, None, files, parent_pid)       # only for writing status before the camera is open
    boot.status("starting")
    try:
        import cv2
        from gesture_classify import classify_gesture
    except Exception as exc:
        boot.status("error", "The camera tools didn't load: " + str(exc)[:120])
        return 1

    if not source:
        print(f"[G.I.L. CAMERA] started (pid {os.getpid()}); camera permission: {perm.camera_status()}", flush=True)
    if not source and not wait_for_camera_permission(perm, boot.status, files, parent_pid):
        print(f"[G.I.L. CAMERA] the camera was not allowed (permission now: {perm.camera_status()}) — giving up", flush=True)
        return 1

    if source:
        cap, idx = FileCapture(cv2, source), 0
        if not cap.isOpened():
            boot.status("error", "Couldn't read the test video.")
            return 1
    else:
        cap, idx = open_camera(cv2, status=boot.status)
        if cap is None:
            msg = "No camera found, or another app is using it."
            boot.status("error", msg)
            print("[G.I.L. CAMERA] " + msg)
            return 1
    print(f"[G.I.L. CAMERA] camera #{idx} is delivering pictures", flush=True)
    if hasattr(cap, "set"):
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, DISPLAY_W)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, DISPLAY_H)

    worker = Worker(cv2, cap, classify_gesture, files, parent_pid, camera_index=idx)

    def _load():
        try:
            worker.set_tracker(Tracker(load_model_bytes(status=worker.status)))
            print("[G.I.L. CAMERA] Hand model ready.")
        except Exception as exc:
            worker.model_error = "The hand-detection model couldn't start: " + str(exc)[:140]
            print("[G.I.L. CAMERA] " + worker.model_error)

    threading.Thread(target=_load, daemon=True, name="GIL-ModelLoad").start()
    worker.status("model", "Loading the hand model…")
    try:
        why = worker.run(max_seconds)
    finally:
        worker.cleanup()
    print(f"[G.I.L. CAMERA] stopped: {why} (frames={worker.frames}, hands_seen={worker.hands_seen})")
    return 1 if why == "no-pictures" else 0
