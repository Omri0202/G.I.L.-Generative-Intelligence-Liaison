"""
face_id.py -- G.I.L. Facial Recognition
Uses InsightFace (ONNX runtime, no TensorFlow) for face detection + recognition.
Model: buffalo_s (downloads automatically on first use).

Three things decide whether this recognises you, and each used to be weak:

  * what it remembers of you — enrolment now keeps several frames taken from
    different angles (see face_login), and every confident sign-in after that
    adds a frame from whatever light you are in now (`learn`);
  * how hard the detector looks — it runs on the full 640-px frame instead of
    shrinking it to 320 first, and a dark, grainy frame gets cleaned up and
    looked at again before we give up on it;
  * how much else it does — only the detector and the recogniser are loaded.
    The model pack also carries 3-D landmarks and an age/gender model, and
    FaceAnalysis used to load and run all of them on every face although
    nothing here reads their output.
"""

import json
import threading
import numpy as np
from pathlib import Path

FACE_DB    = Path(__file__).parent / "data" / "face_db"
EMBED_FILE = Path(__file__).parent / "data" / "face_embeddings.json"
# Frames picked up from confident sign-ins. Kept apart from the enrolment
# frames so a bad run of learning can always be wiped without re-enrolling.
LEARN_FILE = Path(__file__).parent / "data" / "face_learned.json"

_MODEL_PACK = "buffalo_s"

# InsightFace ArcFace cosine similarity: same person > ~0.30, different < ~0.15
_SIM_THRESHOLD = 0.25

# The detector's input size. At 320 a 640x360 webcam frame was shrunk to
# 320x180 before the detector looked at it, so a face at arm's length was a
# few dozen pixels across and a dim one fell under the detection floor.
_DET_SIZE   = (640, 640)
_DET_THRESH = 0.45

# Frames darker than this (mean luminance, 0-255) get a second, cleaned-up look
# when the plain frame shows no face.
_DARK_LUMA = 85.0

# Enrolment keeps up to this many frames of a person.
_MAX_ANCHORS = 8

# Learning from sign-ins: only from a match this sure of itself, only frames
# that add something (a near-copy of a kept frame teaches nothing), and only
# the most recent few, so the gallery follows you rather than growing forever.
_LEARN_MIN_SIM = 0.45
_LEARN_NOVELTY = 0.92
_MAX_LEARNED   = 20

_app      = None
_app_lock = threading.Lock()


def _get_app():
    global _app
    with _app_lock:
        if _app is None:
            from insightface.app import FaceAnalysis
            a = FaceAnalysis(name=_MODEL_PACK,
                             allowed_modules=["detection", "recognition"],
                             providers=["CPUExecutionProvider"])
            a.prepare(ctx_id=0, det_size=_DET_SIZE, det_thresh=_DET_THRESH)
            _app = a
    return _app


def warm_up() -> str | None:
    """Load the models now and run them once, so the first real frame is fast.

    Returns None when recognition is ready, or a short reason when it can't
    run at all (a missing package, a model that failed to download). Loading
    used to happen on the first camera frame, inside the sign-in time limit."""
    try:
        app = _get_app()
        app.get(np.zeros((360, 640, 3), dtype=np.uint8))
        return None
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _luma(frame_bgr) -> float:
    f = frame_bgr[::4, ::4].astype(np.float32)
    return float((0.114 * f[..., 0] + 0.587 * f[..., 1] + 0.299 * f[..., 2]).mean())


def _low_light(frame_bgr):
    """Clean up a dark frame for a second look.

    What loses faces in the dark is sensor noise, not dimness: the detector
    copes with a dim face but not a grainy one. So smooth the grain first,
    then raise local contrast on the lightness channel. Colour is left alone
    so the face still looks like itself to the recogniser."""
    import cv2
    smooth = cv2.GaussianBlur(frame_bgr, (5, 5), 0)
    lab = cv2.cvtColor(smooth, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)


def _detect(frame_bgr):
    """All faces in the frame, with a second, cleaned-up look when it is dark."""
    frame_bgr = np.ascontiguousarray(frame_bgr)
    app = _get_app()
    faces = app.get(frame_bgr)
    if not faces and _luma(frame_bgr) < _DARK_LUMA:
        faces = app.get(_low_light(frame_bgr))
    return faces


def _largest(faces):
    return max(faces, key=lambda f: (f.bbox[2]-f.bbox[0]) * (f.bbox[3]-f.bbox[1]))


def _pose(face) -> tuple[float, float]:
    """Rough head turn from the detector's five key points.

    yaw: 0 facing the camera, positive when the head turns to the person's own
    left (the nose moves toward the right of the unmirrored camera image).
    pitch: where the nose sits between the eyes (0) and the mouth (1); it
    drops as the head tips up. Only compared against itself, never absolute."""
    k = getattr(face, "kps", None)
    if k is None or len(k) < 5:
        return 0.0, 0.5
    le, re, nose, lm, rm = (np.asarray(p, dtype=float) for p in k[:5])
    eye_mid, mouth_mid = (le + re) / 2, (lm + rm) / 2
    eye_dist = float(np.linalg.norm(re - le)) or 1.0
    yaw = float((nose[0] - eye_mid[0]) / eye_dist)
    span = float(mouth_mid[1] - eye_mid[1]) or 1.0
    pitch = float((nose[1] - eye_mid[1]) / span)
    return yaw, pitch


def analyse(frame_bgr) -> dict | None:
    """The largest face in the frame, with what enrolment needs to judge it.

    Returns None when no face is found. Raises when the models can't run."""
    faces = _detect(frame_bgr)
    if not faces:
        return None
    face = _largest(faces)
    x1, y1, x2, y2 = (int(v) for v in face.bbox)
    yaw, pitch = _pose(face)
    width = max(1.0, float(face.bbox[2] - face.bbox[0]))
    return {
        "box": (x1, y1, x2 - x1, y2 - y1),
        "embedding": np.asarray(face.embedding, dtype=np.float32),
        "score": float(getattr(face, "det_score", 1.0)),
        "yaw": yaw,
        "pitch": pitch,
        "count": len(faces),
        # faces nearly as close as this one; someone far behind you isn't a
        # reason to stop enrolment, someone at your shoulder is
        "rivals": sum(1 for f in faces if f is not face
                      and (f.bbox[2] - f.bbox[0]) >= 0.6 * width),
    }


def _cos(a, b) -> float:
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / denom) if denom else 0.0


def _read_gallery(path: Path) -> dict:
    raw = json.loads(path.read_text())
    return {name: [np.array(e, dtype=np.float32) for e in embeds]
            for name, embeds in raw.items()}


def _write_gallery(path: Path, gallery: dict) -> None:
    raw = {name: [np.asarray(e).tolist() for e in embeds]
           for name, embeds in gallery.items() if embeds}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw))
    tmp.replace(path)


class FaceID:

    def __init__(self):
        FACE_DB.mkdir(parents=True, exist_ok=True)
        self._embeddings = {}    # name -> list[np.ndarray]  (enrolment frames)
        self._learned    = {}    # name -> list[np.ndarray]  (from sign-ins)
        self._mtime      = 0.0
        self._learn_mtime = 0.0
        self._lock       = threading.RLock()
        # What the last identify() matched on, so a confirmed sign-in can be
        # learned from without sending the frame again.
        self.last_name       = None
        self.last_similarity = 0.0
        self.last_embedding  = None
        self._load()

    # ---- Persistence ---------------------------------------------------------

    def _load(self):
        with self._lock:
            try:
                if EMBED_FILE.exists():
                    mtime = EMBED_FILE.stat().st_mtime
                    if mtime > self._mtime:
                        self._embeddings = _read_gallery(EMBED_FILE)
                        self._mtime = mtime
            except Exception:
                pass
            try:
                if LEARN_FILE.exists():
                    mtime = LEARN_FILE.stat().st_mtime
                    if mtime > self._learn_mtime:
                        self._learned = _read_gallery(LEARN_FILE)
                        self._learn_mtime = mtime
            except Exception:
                pass

    def _save(self):
        with self._lock:
            _write_gallery(EMBED_FILE, self._embeddings)

    def _save_learned(self):
        with self._lock:
            _write_gallery(LEARN_FILE, self._learned)

    def _gallery(self, name):
        return list(self._embeddings.get(name, [])) + list(self._learned.get(name, []))

    # ---- Public API ----------------------------------------------------------

    def enroll(self, frame_bgr, name="Omri"):
        """Detect face in frame, extract embedding, save to database.
        Returns (True, facial_area_dict) or (False, error_str).
        """
        try:
            sample = analyse(frame_bgr)
        except Exception as exc:
            return False, str(exc)

        if sample is None:
            return False, "No face detected."

        x, y, w, h = sample["box"]
        self._save_crop(frame_bgr, name, sample["box"])

        with self._lock:
            self._load()
            self._embeddings.setdefault(name, []).append(sample["embedding"])
            self._embeddings[name] = self._embeddings[name][-_MAX_ANCHORS:]
            self._save()

        return True, {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}

    def enroll_samples(self, name, embeddings, frame_bgr=None, box=None) -> bool:
        """Make these frames (taken from several angles) `name`'s enrolment,
        replacing any earlier one. Frames learned from sign-ins are kept."""
        embeds = [np.asarray(e, dtype=np.float32) for e in embeddings][-_MAX_ANCHORS:]
        if not embeds or not name:
            return False
        if frame_bgr is not None and box is not None:
            self._save_crop(frame_bgr, name, box)
        with self._lock:
            self._load()
            self._embeddings[name] = embeds
            self._save()
        return True

    def learn(self, name, embedding, similarity) -> bool:
        """Keep a frame from a confident sign-in, so recognition adapts to the
        light and angles you actually sit in. Returns True when it was kept."""
        if not name or embedding is None or similarity < _LEARN_MIN_SIM:
            return False
        emb = np.asarray(embedding, dtype=np.float32)
        with self._lock:
            self._load()
            anchors = self._embeddings.get(name)
            if not anchors:
                return False                    # never learn a name nobody enrolled
            # Measured against what was enrolled, not against earlier learned
            # views, so the gallery can't drift away from you one step at a time.
            if max(_cos(emb, e) for e in anchors) < _LEARN_MIN_SIM:
                return False
            if any(_cos(emb, e) >= _LEARN_NOVELTY for e in self._gallery(name)):
                return False
            kept = self._learned.setdefault(name, [])
            kept.append(emb)
            self._learned[name] = kept[-_MAX_LEARNED:]
            try:
                self._save_learned()
            except Exception:
                return False
        return True

    def identify(self, frame_bgr):
        """
        Returns:
          {"name": str|None, "confidence": float,
           "face_box": (x,y,w,h)|None,
           "status": "match"|"unknown"|"no_face"|"no_enrolled"|"error"}
        confidence is normalized to [0, 1]. face_box is filled whenever a face
        is in view, even when nobody is enrolled. "error" (with an "error"
        string) means recognition itself can't run, which is not the same as
        not seeing a face.
        """
        self._load()
        self.last_name, self.last_similarity, self.last_embedding = None, 0.0, None

        try:
            sample = analyse(frame_bgr)
        except Exception as exc:
            return {"name": None, "confidence": 0.0, "face_box": None,
                    "status": "error", "error": f"{type(exc).__name__}: {exc}"}

        if sample is None:
            status = "no_face" if self._embeddings else "no_enrolled"
            return {"name": None, "confidence": 0.0,
                    "face_box": None, "status": status}

        face_box = tuple(int(v) for v in sample["box"])
        if not self._embeddings:
            return {"name": None, "confidence": 0.0,
                    "face_box": face_box, "status": "no_enrolled"}

        embedding = sample["embedding"]
        best_name = None
        best_sim  = -2.0
        with self._lock:
            for name in self._embeddings:
                gallery = self._gallery(name)
                if not gallery:
                    continue
                sim = max(_cos(embedding, e) for e in gallery)
                if sim > best_sim:
                    best_sim  = sim
                    best_name = name

        # Normalize cosine similarity from [-1,1] → [0,1] for display
        confidence = float((best_sim + 1.0) / 2.0)

        if best_sim >= _SIM_THRESHOLD:
            self.last_name       = best_name
            self.last_similarity = float(best_sim)
            self.last_embedding  = embedding
            return {"name": best_name, "confidence": confidence,
                    "face_box": face_box, "status": "match"}
        return {"name": "UNKNOWN", "confidence": confidence,
                "face_box": face_box, "status": "unknown"}

    def has_enrolled(self):
        self._load()
        return bool(self._embeddings)

    # ---- helpers -------------------------------------------------------------

    @staticmethod
    def _save_crop(frame_bgr, name, box):
        try:
            import cv2
            x, y, w, h = (int(v) for v in box)
            pad = 20
            crop = frame_bgr[max(0, y-pad): min(frame_bgr.shape[0], y+h+pad),
                             max(0, x-pad): min(frame_bgr.shape[1], x+w+pad)]
            if crop.size:
                cv2.imwrite(str(FACE_DB / f"{name}.jpg"), np.ascontiguousarray(crop))
        except Exception:
            pass

    @staticmethod
    def _cosine_sim(a, b):
        return _cos(a, b)
