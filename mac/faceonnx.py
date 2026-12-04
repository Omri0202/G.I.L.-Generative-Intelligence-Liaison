"""
mac/faceonnx.py — face detection + recognition for the Mac, with just onnxruntime.

G.I.L.'s sign-in uses InsightFace (a "buffalo_s" pair of small neural networks). The InsightFace *package*
has to be compiled on the person's computer, which a downloaded app can't do. The networks themselves are
plain ONNX files, so this module runs them directly with onnxruntime (which has a ready-made Mac build for
both chip types) and gives face_id.py the same `.get(picture)` answer InsightFace would:

    detector   det_500m.onnx  (SCRFD)     finds faces and their 5 landmarks
    recogniser w600k_mbf.onnx (ArcFace)   turns an aligned 112×112 face into 512 numbers

The two files are fetched once (about 120 MB, from InsightFace's own release page) and kept in
Application Support/G.I.L./models. Nothing about a face ever leaves the Mac: the pictures are processed
here and only the 512 numbers are kept.
"""

from __future__ import annotations

import os
import threading
import zipfile
from pathlib import Path

import numpy as np

from .helper import HELPER

MODEL_ZIP_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_s.zip"
DETECTOR, RECOGNISER = "det_500m.onnx", "w600k_mbf.onnx"
MIN_BYTES = {DETECTOR: 1_000_000, RECOGNISER: 5_000_000}          # a half-downloaded file is smaller than this

# where the five landmarks of a face should land in a 112×112 picture (eyes, nose, mouth corners)
ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                        [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)


# ── the model files ────────────────────────────────────────────────────────────

def models_dir() -> Path:
    from gilplat import data_dir
    return data_dir() / "models" / "buffalo_s"


def have_models(folder: Path | None = None) -> bool:
    folder = folder or models_dir()
    try:
        return all((folder / n).is_file() and (folder / n).stat().st_size >= MIN_BYTES[n] for n in MIN_BYTES)
    except OSError:
        return False


def download_models(progress=lambda done, total: None, folder: Path | None = None, url: str = MODEL_ZIP_URL,
                    opener=None) -> tuple[bool, str]:
    """Fetch the zip, keep only the two files this module needs. (ok, plain message)."""
    import tempfile
    folder = folder or models_dir()
    if have_models(folder):
        return True, "The face model is already on this Mac."
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"I couldn't make the folder for the face model ({exc})."
    tmp = None
    try:
        if opener is None:
            import requests
            resp = requests.get(url, stream=True, timeout=30)
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or 0)
            chunks = resp.iter_content(1 << 20)
        else:
            chunks, total = opener(url)
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False, dir=str(folder)) as fh:
            tmp = fh.name
            done = 0
            for chunk in chunks:
                fh.write(chunk)
                done += len(chunk)
                progress(done, total)
        with zipfile.ZipFile(tmp) as z:
            names = {Path(n).name: n for n in z.namelist()}
            for want in MIN_BYTES:
                if want not in names:
                    return False, f"The download didn't contain {want}. Try again, or send the report to {HELPER}."
                with z.open(names[want]) as src, open(folder / (want + ".part"), "wb") as dst:
                    while True:
                        block = src.read(1 << 20)
                        if not block:
                            break
                        dst.write(block)
                os.replace(folder / (want + ".part"), folder / want)
        if not have_models(folder):
            return False, "The face model downloaded, but it looks damaged. Try again."
        return True, "The face model is ready."
    except Exception as exc:                                   # no internet, disk full, bad zip …
        return False, f"I couldn't download the face model: {type(exc).__name__}. Check the internet and try again."
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ── geometry ───────────────────────────────────────────────────────────────────

def _distance2bbox(points, distance):
    x1 = points[:, 0] - distance[:, 0]
    y1 = points[:, 1] - distance[:, 1]
    x2 = points[:, 0] + distance[:, 2]
    y2 = points[:, 1] + distance[:, 3]
    return np.stack([x1, y1, x2, y2], axis=-1)


def _distance2kps(points, distance):
    out = []
    for i in range(0, distance.shape[1], 2):
        out.append(points[:, i % 2] + distance[:, i])
        out.append(points[:, i % 2 + 1] + distance[:, i + 1])
    return np.stack(out, axis=-1)


def _nms(dets, thresh):
    x1, y1, x2, y2, scores = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


def similarity_transform(src, dst) -> np.ndarray:
    """The 2×3 matrix that best maps the points `src` onto `dst` using only shift, turn and one scale (least squares)."""
    src, dst = np.asarray(src, np.float64), np.asarray(dst, np.float64)
    n = src.shape[0]
    sm, dm = src.mean(0), dst.mean(0)
    sc, dc = src - sm, dst - dm
    cov = dc.T @ sc / n
    u, s, vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[-1] = -1
    r = u @ np.diag(d) @ vt
    var = (sc ** 2).sum() / n
    scale = (s * d).sum() / var if var > 0 else 1.0
    t = dm - scale * (r @ sm)
    return np.hstack([scale * r, t[:, None]]).astype(np.float32)


def align_face(img_bgr, landmarks, size: int = 112):
    import cv2
    m = similarity_transform(landmarks, ARCFACE_DST * (size / 112.0))
    return cv2.warpAffine(img_bgr, m, (size, size), borderValue=0.0)


# ── the two networks ───────────────────────────────────────────────────────────

class Face:
    """What InsightFace gives back for one face — the parts G.I.L. uses."""
    def __init__(self, bbox, kps, det_score):
        self.bbox = np.asarray(bbox, np.float32)
        self.kps = np.asarray(kps, np.float32)
        self.det_score = float(det_score)
        self.embedding = None

    @property
    def normed_embedding(self):
        if self.embedding is None:
            return None
        n = np.linalg.norm(self.embedding)
        return self.embedding / n if n else self.embedding


class Detector:
    def __init__(self, session, det_thresh: float = 0.5, nms_thresh: float = 0.4):
        self.session = session
        self.input_name = session.get_inputs()[0].name
        self.output_names = [o.name for o in session.get_outputs()]
        n = len(self.output_names)
        if n not in (6, 9, 10, 15):
            raise ValueError(f"this isn't the face detector I expected ({n} outputs)")
        self.fmc = 3 if n in (6, 9) else 5
        self.strides = [8, 16, 32] if self.fmc == 3 else [8, 16, 32, 64, 128]
        self.num_anchors = 2
        self.use_kps = n in (9, 15)
        self.det_thresh, self.nms_thresh = det_thresh, nms_thresh
        self._centers: dict = {}

    def _forward(self, det_img):
        import cv2
        h, w = det_img.shape[:2]
        blob = cv2.dnn.blobFromImage(det_img, 1.0 / 128, (w, h), (127.5, 127.5, 127.5), swapRB=True)
        outs = self.session.run(self.output_names, {self.input_name: blob})
        scores_l, boxes_l, kps_l = [], [], []
        for idx, stride in enumerate(self.strides):
            scores = outs[idx]
            bbox_preds = outs[idx + self.fmc] * stride
            kps_preds = outs[idx + self.fmc * 2] * stride if self.use_kps else None
            fh, fw = h // stride, w // stride
            key = (fh, fw, stride)
            centers = self._centers.get(key)
            if centers is None:
                centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
                centers = (centers * stride).reshape((-1, 2))
                if self.num_anchors > 1:
                    centers = np.stack([centers] * self.num_anchors, axis=1).reshape((-1, 2))
                self._centers[key] = centers
            pos = np.where(scores >= self.det_thresh)[0]
            boxes = _distance2bbox(centers, bbox_preds)
            scores_l.append(scores[pos])
            boxes_l.append(boxes[pos])
            if self.use_kps:
                kps = _distance2kps(centers, kps_preds).reshape((-1, 5, 2))
                kps_l.append(kps[pos])
        return scores_l, boxes_l, kps_l

    def detect(self, img_bgr, input_size=(320, 320)):
        import cv2
        im_ratio = float(img_bgr.shape[0]) / img_bgr.shape[1]
        model_ratio = float(input_size[1]) / input_size[0]
        if im_ratio > model_ratio:
            new_h = input_size[1]
            new_w = int(new_h / im_ratio)
        else:
            new_w = input_size[0]
            new_h = int(new_w * im_ratio)
        scale = float(new_h) / img_bgr.shape[0]
        det_img = np.zeros((input_size[1], input_size[0], 3), dtype=np.uint8)
        det_img[:new_h, :new_w, :] = cv2.resize(img_bgr, (new_w, new_h))
        scores_l, boxes_l, kps_l = self._forward(det_img)
        scores = np.vstack(scores_l)
        if scores.size == 0:
            return []
        order = scores.ravel().argsort()[::-1]
        boxes = np.vstack(boxes_l) / scale
        kps = np.vstack(kps_l) / scale if self.use_kps else None
        pre = np.hstack((boxes, scores)).astype(np.float32, copy=False)[order, :]
        keep = _nms(pre, self.nms_thresh)
        det = pre[keep, :]
        kps = kps[order, :, :][keep, :, :] if kps is not None else None
        return [Face(det[i, :4], kps[i] if kps is not None else np.zeros((5, 2)), det[i, 4]) for i in range(det.shape[0])]


class Recogniser:
    def __init__(self, session):
        self.session = session
        self.input_name = session.get_inputs()[0].name
        self.output_names = [o.name for o in session.get_outputs()]

    def embed(self, img_bgr, face: Face):
        import cv2
        aligned = align_face(img_bgr, face.kps, 112)
        blob = cv2.dnn.blobFromImages([aligned], 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
        out = self.session.run(self.output_names, {self.input_name: blob})[0]
        return np.asarray(out).flatten()


class FaceAnalysis:
    """Drop-in for `insightface.app.FaceAnalysis(name="buffalo_s")` as face_id.py uses it: `.get(frame_bgr)`."""

    def __init__(self, folder: Path | None = None, det_size=(320, 320), providers=("CPUExecutionProvider",)):
        import onnxruntime as ort
        folder = Path(folder) if folder else models_dir()
        if not have_models(folder):
            raise FileNotFoundError("The face model hasn't been downloaded yet.")
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self.detector = Detector(ort.InferenceSession(str(folder / DETECTOR), opts, providers=list(providers)))
        self.recogniser = Recogniser(ort.InferenceSession(str(folder / RECOGNISER), opts, providers=list(providers)))
        self.det_size = det_size
        self._lock = threading.Lock()

    def get(self, img_bgr, max_num: int = 0):
        with self._lock:
            faces = self.detector.detect(img_bgr, self.det_size)
            if max_num > 0:
                faces = faces[:max_num]
            for f in faces:
                f.embedding = self.recogniser.embed(img_bgr, f)
            return faces
