"""
face_assets.py — the files the scanner's live face mesh runs on.

The mesh is drawn in the browser by MediaPipe's face landmarker (478 points per
frame, on the GPU). Its script, its WebAssembly runtime and its model are
fetched once from their official homes — the npm registry and Google's model
store — checked against pinned hashes, and kept under data/face_tracker/, so
every later start works offline. The scan page asks for them by bare name at
/mp/<name>; only the names below are ever served.

If anything here fails, the page simply draws without the mesh. Nothing in
sign-in depends on these files.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import threading
import urllib.request
from pathlib import Path

from logger import get as _get_log

log = _get_log("faceassets")

VERSION = "0.10.35"     # @mediapipe/tasks-vision

_DIR = Path(__file__).parent / "data" / "face_tracker" / VERSION

_TARBALL = (f"https://registry.npmjs.org/@mediapipe/tasks-vision/-/"
            f"tasks-vision-{VERSION}.tgz")
_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
              "face_landmarker/float16/1/face_landmarker.task")

# name -> (path inside the npm package or None for the model, sha256, type)
_FILES = {
    "vision_bundle.mjs": (
        "package/vision_bundle.mjs",
        "55d7ab624fbb70dcc5adc4ae6d7ea9cfcb569139d3dbfbf2b1deafcb966bc0fe",
        "text/javascript"),
    "vision_wasm_internal.js": (
        "package/wasm/vision_wasm_internal.js",
        "e7fd9858e8e8f221d9b96eddc11f8e077f263e0b7bbd79d3cbe882b134274f8c",
        "text/javascript"),
    "vision_wasm_internal.wasm": (
        "package/wasm/vision_wasm_internal.wasm",
        "6a5c64584c2ab61c763b6e204afbdbc7ce1caf7f5216187322bca8df94f646bc",
        "application/wasm"),
    "vision_wasm_nosimd_internal.js": (
        "package/wasm/vision_wasm_nosimd_internal.js",
        "438d1fe8ff7f4d946025bc211c291543c037d8a3785ed4eee60f1f521b236296",
        "text/javascript"),
    "vision_wasm_nosimd_internal.wasm": (
        "package/wasm/vision_wasm_nosimd_internal.wasm",
        "8a3092d34c79d3f57e6ba8592105e8a90f6b07c27891ffecd14cca428bfd3e31",
        "application/wasm"),
    "face_landmarker.task": (
        None,
        "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
        "application/octet-stream"),
}

_lock = threading.Lock()
_failed: set[str] = set()       # don't retry a failed download every request


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fetch(url: str, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "GIL-face-tracker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _store(name: str, data: bytes) -> bool:
    expected = _FILES[name][1]
    if _sha256(data) != expected:
        log.warning("face tracker file %s failed its hash check — not used", name)
        return False
    _DIR.mkdir(parents=True, exist_ok=True)
    tmp = _DIR / (name + ".part")
    tmp.write_bytes(data)
    tmp.replace(_DIR / name)
    return True


def _download(name: str) -> None:
    """Fetch `name` (and, for package files, the rest of the package with it)."""
    inner = _FILES[name][0]
    if inner is None:
        _store(name, _fetch(_MODEL_URL))
        return
    blob = _fetch(_TARBALL, timeout=120.0)
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        for fname, (path, _h, _t) in _FILES.items():
            if path is None or (_DIR / fname).is_file():
                continue
            try:
                member = tar.getmember(path)
                f = tar.extractfile(member)
            except KeyError:
                continue
            if f is not None:
                _store(fname, f.read())


def _ensure(name: str) -> Path | None:
    target = _DIR / name
    if target.is_file():
        return target
    with _lock:
        if target.is_file():
            return target
        if name in _failed:
            return None
        try:
            _download(name)
        except Exception as exc:
            log.info("face tracker file %s unavailable: %s", name, exc)
        if not target.is_file():
            _failed.add(name)
            return None
    return target


def get(name: str) -> tuple[bytes, str] | None:
    """The bytes and content type for one tracker file, or None."""
    if name not in _FILES:
        return None
    path = _ensure(name)
    if path is None:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if _sha256(data) != _FILES[name][1]:          # damaged on disk
        try:
            path.unlink()
        except OSError:
            pass
        return None
    return data, _FILES[name][2]


def prefetch() -> None:
    """Start fetching what the page will ask for, without waiting on it."""
    def _run():
        for name in ("vision_bundle.mjs", "vision_wasm_internal.wasm",
                     "face_landmarker.task"):
            _ensure(name)
    threading.Thread(target=_run, daemon=True, name="GIL-FaceAssets").start()
