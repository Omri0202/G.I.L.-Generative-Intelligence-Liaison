"""
face_login.py — G.I.L.'s biometric front door.

Runs BEFORE the password screen: the scanner comes up full-screen, GIL looks at
you, and if it recognises an enrolled face you're straight in. Anything else —
no camera, nobody enrolled, an unfamiliar face, or you pressing Esc — falls
through to the normal username/password window, so this can never lock you out.

Deliberately self-contained: it stands up its own tiny HTTP server for the scan
page, because at this point in start-up the main web chat doesn't exist yet.

Recognition models load in the background the moment the scanner starts, and
the time limit only starts once they are ready and the camera is sending
frames. They used to load on the first frame, inside the limit.
"""

from __future__ import annotations

import base64
import collections
import io
import json
import queue
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from logger import get as _get_log

log = _get_log("facelogin")

_SCAN_PAGE = Path(__file__).parent / "web_chat" / "scan.html"
_TIMEOUT = 25.0          # seconds to find a face before handing over to password
_ENROLL_TIMEOUT = 45.0   # enrolment asks you to turn your head, so allow longer
_WARMUP_LIMIT = 150.0    # first run downloads the face model; don't wait forever

# Enrolment keeps this many frames: two looking straight at the camera, then
# one turned each way, one tipped up and one tipped down.
ENROLL_SAMPLES = 6
_POSES = ("centre", "centre", "left", "right", "up", "down")
_YAW_TURN = 0.14         # how far a turn has to go to count as one (see face_id._pose)
_PITCH_TIP = 0.09
_SAMPLE_GAP = 0.35       # seconds between kept frames, so they aren't copies
_ANY_ANGLE_AFTER = 12.0  # stop insisting on an angle you can't seem to do
_MIN_FACE_PX = 90        # a face narrower than this (in the 640-px frame) is too far


def _decode(data_url: str):
    """One browser frame (a JPEG data URL) as a BGR array, or None."""
    import numpy as np
    from PIL import Image
    raw = base64.b64decode((data_url or "").split(",", 1)[-1])
    if not raw:
        return None
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    return np.ascontiguousarray(np.array(img)[:, :, ::-1])   # PIL is RGB; FaceID wants BGR


def _identify(face_id, data_url: str) -> dict:
    """Decode one browser frame and ask FaceID who it is."""
    try:
        bgr = _decode(data_url)
        if bgr is None:
            return {"status": "no_face", "confidence": 0.0, "face_box": None}
        res = dict(face_id.identify(bgr))
    except Exception:
        log.debug("frame identify failed", exc_info=True)
        return {"status": "no_face", "confidence": 0.0, "face_box": None}
    try:
        import face_id as _fid
        # on the same 0..1 scale as "confidence", so the two can be compared
        res["threshold"] = (float(getattr(_fid, "_SIM_THRESHOLD", 0.25)) + 1.0) / 2.0
        res["enrolled"] = len(getattr(face_id, "_embeddings", {}) or {})
    except Exception:
        pass
    return res


def enroll_user(name: str, timeout: float = _ENROLL_TIMEOUT) -> bool:
    """Register `name`'s face, using the same scanner UI in enrol mode.

    Called after a password sign-in by someone the camera didn't recognise, so
    the next time they open GIL their face alone gets them in."""
    return _run_scanner(mode="enroll", enroll_name=name, timeout=timeout) is not None


class _Enrolment:
    """Collects frames of one face from several angles.

    This used to register whatever single frame came first — and, because it
    asked identify() for the face box and identify() returns none while nobody
    is enrolled, it never registered anything at all on a first enrolment."""

    def __init__(self, name: str):
        self.name = name
        self.samples: list = []          # embeddings
        self.filled: list[str] = []      # pose of each kept sample
        self.base_pitch: float | None = None
        self.started = time.time()
        self.last_kept = 0.0
        self.best = None                 # (frame, box) of the straightest frame
        self.best_is_centre = False
        self.done = False

    def _pose_of(self, s) -> str:
        if self.base_pitch is None:
            return "centre" if abs(s["yaw"]) < _YAW_TURN / 2 else ""
        if s["yaw"] >= _YAW_TURN:
            return "left"                # the person's own left (see face_id._pose)
        if s["yaw"] <= -_YAW_TURN:
            return "right"
        if s["pitch"] <= self.base_pitch - _PITCH_TIP:
            return "up"
        if s["pitch"] >= self.base_pitch + _PITCH_TIP:
            return "down"
        return "centre"

    def _missing(self) -> list[str]:
        left = list(_POSES)
        for p in self.filled:
            if p in left:
                left.remove(p)
        return left

    def _hint(self) -> str:
        missing = self._missing()
        if not missing:
            return "Hold still"
        nxt = missing[0]
        return {"centre": "Look straight at the camera",
                "left": "Slowly turn your head to the left",
                "right": "Now slowly to the right",
                "up": "Tilt your chin up a little",
                "down": "And down a little"}[nxt]

    def step(self, face_id_mod, bgr) -> dict:
        s = face_id_mod.analyse(bgr)
        out = {"status": "enrolling", "captured": len(self.samples),
               "needed": ENROLL_SAMPLES, "face_box": None, "confidence": 0.0}
        if s is None:
            out.update(status="no_face", hint="Look at the camera")
            return out
        out["face_box"] = tuple(int(v) for v in s["box"])
        if s["rivals"]:
            out["hint"] = "Only one face in view, please"
            return out
        if s["box"][2] < _MIN_FACE_PX:
            out["hint"] = "Come a little closer"
            return out

        now = time.time()
        pose = self._pose_of(s)
        missing = self._missing()
        relaxed = now - self.started > _ANY_ANGLE_AFTER
        take = (now - self.last_kept >= _SAMPLE_GAP and s["score"] >= 0.6
                and (pose in missing or (relaxed and missing)))
        if take:
            if pose not in missing:
                pose = missing[-1]           # relaxed: count it toward what's left
            emb = s["embedding"]
            if all(face_id_mod._cos(emb, e) < 0.985 for e in self.samples):
                self.samples.append(emb)
                self.filled.append(pose)
                self.last_kept = now
                if pose == "centre":
                    if self.base_pitch is None:
                        self.base_pitch = s["pitch"]
                    if not self.best_is_centre:
                        self.best, self.best_is_centre = (bgr, s["box"]), True
                elif self.best is None:
                    self.best = (bgr, s["box"])     # a photo for the face list
        out["captured"] = len(self.samples)
        out["hint"] = self._hint()
        return out


def scan_for_user(timeout: float = _TIMEOUT) -> str | None:
    """Show the scanner and return the recognised username, or None."""
    return _run_scanner(mode="identify", timeout=timeout)


def _run_scanner(mode: str = "identify", enroll_name: str = "",
                 timeout: float = _TIMEOUT) -> str | None:
    if not _SCAN_PAGE.is_file():
        return None
    try:
        import face_id as face_id_mod
        from face_id import FaceID
        face_id = FaceID()
        if mode == "identify" and not face_id.has_enrolled():
            log.info("no enrolled faces — skipping biometric login")
            return None
    except Exception:
        log.debug("FaceID unavailable", exc_info=True)
        return None

    # Load the recogniser while the window opens, and fetch the live mesh's
    # files; neither should spend the sign-in time limit.
    ready = threading.Event()
    engine_error: list = [None]

    def _warm():
        engine_error[0] = face_id_mod.warm_up()
        if engine_error[0]:
            log.warning("face recognition can't run: %s", engine_error[0])
        ready.set()
    threading.Thread(target=_warm, daemon=True, name="GIL-FaceWarm").start()
    try:
        import face_assets
        face_assets.prefetch()
    except Exception:
        face_assets = None

    html = _SCAN_PAGE.read_text(encoding="utf-8")
    result: queue.Queue = queue.Queue(maxsize=1)
    # the page polls until it has two consecutive matches, then calls face_confirmed
    saw_any_frame = threading.Event()
    cancelled = threading.Event()      # user chose the password route
    done = threading.Event()           # page finished its greeting and closed
    enrolment = _Enrolment(enroll_name) if mode == "enroll" else None
    recent_matches: collections.deque = collections.deque(maxlen=4)

    def _learn_from(name: str) -> None:
        """A confirmed sign-in: keep one of its frames, so next time works in
        this light. The least familiar frame that is still a confident match
        teaches the most; learn() refuses one that is too far or too close."""
        try:
            pick = min((m for m in list(recent_matches)
                        if m[0] == name and m[1] >= face_id_mod._LEARN_MIN_SIM),
                       key=lambda m: m[1], default=None)
            if pick is not None and face_id.learn(name, pick[2], pick[1]):
                log.info("learned a new view of %s (similarity %.2f)", name, pick[1])
        except Exception:
            log.debug("learning from sign-in failed", exc_info=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, ctype, body: bytes, cache: bool = False):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if cache:
                self.send_header("Cache-Control", "max-age=31536000, immutable")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def do_GET(self):
            route = self.path.split("?", 1)[0]
            if route in ("/", "/scan", "/scan.html"):
                self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
            elif route.startswith("/mp/") and face_assets is not None:
                got = face_assets.get(route[len("/mp/"):])
                if got:
                    self._send(200, got[1], got[0], cache=True)
                else:
                    self._send(404, "text/plain", b"no")
            else:
                self._send(404, "text/plain", b"no")

        def do_POST(self):
            if self.path.split("?", 1)[0] != "/api":
                return self._send(404, "text/plain", b"no")
            n = int(self.headers.get("Content-Length", 0) or 0)
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                req = {}
            method = req.get("method", "")
            args = req.get("args") or []
            out = None
            if method == "scan_status":
                out = {"ready": ready.is_set(), "error": engine_error[0],
                       "mode": mode, "needed": ENROLL_SAMPLES}
            elif method == "face_scan":
                if not ready.is_set():
                    out = {"status": "warming", "confidence": 0.0, "face_box": None}
                elif engine_error[0]:
                    out = {"status": "error", "error": engine_error[0],
                           "confidence": 0.0, "face_box": None}
                elif mode == "enroll":
                    saw_any_frame.set()
                    out = self._enroll(args[0] if args else "")
                else:
                    saw_any_frame.set()
                    out = _identify(face_id, args[0] if args else "")
                    if out.get("status") == "match" and face_id.last_embedding is not None:
                        recent_matches.append((out.get("name"), face_id.last_similarity,
                                               face_id.last_embedding))
            elif method == "face_confirmed":
                name = (args[0] if args else "") or ""
                out = {"ok": True}
                # A confirmation that lands after the user asked for the
                # password screen must not sign them in behind their back.
                if name and not cancelled.is_set() and not result.full():
                    result.put(name)
                    if mode == "identify":
                        threading.Thread(target=_learn_from, args=(name,),
                                         daemon=True, name="GIL-FaceLearn").start()
            elif method == "scan_cancel":
                # "Use password instead" (or Esc) — stop waiting immediately,
                # and DISCARD anything recognition already queued. A face can
                # be confirmed in the same instant the button is pressed, and
                # the person pressing it has asked for the password route: an
                # explicit choice outranks a match that merely arrived first.
                out = {"ok": True}
                cancelled.set()
                try:
                    while True:
                        result.get_nowait()
                except queue.Empty:
                    pass
            elif method == "scan_done":
                out = {"ok": True}
                done.set()
            self._send(200, "application/json",
                       json.dumps({"result": out}).encode("utf-8"))

        def _enroll(self, data_url: str) -> dict:
            """One enrolment frame. Reports progress; once every angle is in,
            saves them and reports a "match" so the page runs its normal
            confirm sequence."""
            if enrolment.done:
                return {"status": "match", "name": enroll_name, "confidence": 1.0,
                        "captured": ENROLL_SAMPLES, "needed": ENROLL_SAMPLES,
                        "face_box": None}
            try:
                bgr = _decode(data_url)
                if bgr is None:
                    return {"status": "no_face", "confidence": 0.0, "face_box": None}
                out = enrolment.step(face_id_mod, bgr)
            except Exception:
                log.debug("enrolment frame failed", exc_info=True)
                return {"status": "no_face", "confidence": 0.0, "face_box": None}
            if len(enrolment.samples) >= ENROLL_SAMPLES:
                frame, box = enrolment.best or (None, None)
                if face_id.enroll_samples(enroll_name, enrolment.samples, frame, box):
                    enrolment.done = True
                    out.update(status="match", name=enroll_name, confidence=1.0)
            return out

    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except Exception:
        log.debug("scan server failed to bind", exc_info=True)
        return None
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True,
                     name="GIL-FaceLogin").start()

    # Tell the page which job it is doing. Enrolment and login look identical
    # otherwise, and an enrolment window offering "Use password instead" reads
    # as a login prompt that ignores you — which is exactly how it was read.
    proc = _open_fullscreen(f"http://127.0.0.1:{port}/scan?mode={mode}")

    name = None
    try:
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            if cancelled.is_set():          # they asked for the password screen
                break
            if engine_error[0]:
                # Recognition can't run. Give the page a moment to say so,
                # then go straight to the password rather than wait it out.
                time.sleep(3.0)
                break
            try:
                name = result.get(timeout=0.25)
                break
            except queue.Empty:
                # The clock only counts once the models are loaded and the
                # camera is sending frames.
                if not (ready.is_set() and saw_any_frame.is_set()):
                    if time.time() - started > _WARMUP_LIMIT:
                        log.info("face scanner never got going — using the password")
                        break
                    deadline = time.time() + timeout
        # Recognised: wait for the page to show its greeting and close ITSELF —
        # the server must outlive that, since the page still calls scan_done.
        if name:
            done.wait(timeout=6.0)
    finally:
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass
        _close(proc)

    # The cancel flag is authoritative at the end too, in case a match was
    # already in hand when the button was pressed.
    if cancelled.is_set():
        log.info("biometric login cancelled — user asked for the password")
        return None
    if name:
        log.info("biometric login: %s", name)
    else:
        log.info("biometric login found no match — falling back to password")
    return name


def _open_fullscreen(url: str):
    """Open the scanner as a chromeless full-screen window.

    Uses its OWN profile dir, not the chat's: sharing one means Chromium hands
    the URL to an already-running instance and our Popen exits immediately, so
    we'd hold a PID that owns nothing and couldn't close the window."""
    data_dir = Path(__file__).parent / "data" / "_scan_profile"
    for exe in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "msedge", "chrome",
    ):
        try:
            return subprocess.Popen(
                [exe, f"--app={url}", "--start-fullscreen",
                 f"--user-data-dir={data_dir}",
                 "--no-first-run", "--no-default-browser-check",
                 "--disable-extensions"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (FileNotFoundError, OSError):
            continue
    return None


def _close(proc):
    """Make sure the scanner window is gone.

    The page closes itself on success; this is the backstop for the cases where
    window.close() is refused. Chromium spawns a tree of child processes, so a
    plain terminate() on the parent can leave the window up — kill the tree."""
    if proc is None:
        return
    if proc.poll() is not None:
        return                      # already exited
    try:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, timeout=5,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
