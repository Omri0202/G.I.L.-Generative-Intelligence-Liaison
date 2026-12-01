"""Face sign-in: enrolment across angles, learning from sign-ins, the scan
page's contract and the mesh files it is allowed to load.

None of this needs the face models: recognition is stubbed with scripted
detections, and embeddings are synthetic unit vectors.
"""

import math
import random
import types
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

import face_assets  # noqa: E402
import face_id  # noqa: E402
import face_login  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# ── helpers ──────────────────────────────────────────────────────────────────

def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def _near(base, cos, seed):
    """A unit vector whose cosine with `base` is exactly `cos`."""
    rng = np.random.default_rng(seed)
    r = rng.normal(size=base.shape).astype(np.float32)
    r -= r.dot(base) * base
    r = _unit(r)
    return _unit(cos * base + math.sqrt(1 - cos * cos) * r)


def _cos(a, b):
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(face_login.time, "time", c)
    return c


def _stub(samples):
    """A face_id stand-in whose analyse() returns the next scripted detection."""
    it = iter(samples)
    return types.SimpleNamespace(analyse=lambda frame: next(it), _cos=_cos)


def _det(yaw=0.0, pitch=0.5, width=200, rivals=0, score=0.9, seed=0):
    return {"box": (100, 60, width, int(width * 1.2)), "yaw": yaw, "pitch": pitch,
            "score": score, "count": 1 + rivals, "rivals": rivals,
            "embedding": _unit(np.random.default_rng(seed).normal(size=512))}


# ── enrolment ────────────────────────────────────────────────────────────────

def test_enrolment_walks_through_each_angle(clock):
    e = face_login._Enrolment("Omri")
    turn, tip = face_login._YAW_TURN, face_login._PITCH_TIP
    script = [
        _det(yaw=0.0, seed=1),                 # centre
        _det(yaw=0.01, seed=2),                # centre again
        _det(yaw=turn + 0.05, seed=3),         # their left
        _det(yaw=-turn - 0.05, seed=4),        # their right
        _det(pitch=0.5 - tip - 0.03, seed=5),  # chin up
        _det(pitch=0.5 + tip + 0.03, seed=6),  # chin down
    ]
    mod = _stub(script)
    hints = []
    for _ in script:
        clock.t += face_login._SAMPLE_GAP + 0.01
        out = e.step(mod, object())
        hints.append(out["hint"])
    assert out["captured"] == face_login.ENROLL_SAMPLES
    assert sorted(e.filled) == sorted(face_login._POSES)
    assert hints[1] == "Slowly turn your head to the left"
    assert hints[2] == "Now slowly to the right"
    assert hints[-1] == "Hold still"
    assert e.best is not None and e.best_is_centre


def test_enrolment_does_not_keep_copies_or_rushed_frames(clock):
    e = face_login._Enrolment("Omri")
    same = _det(seed=7)
    mod = _stub([same, _det(seed=8), same, _det(seed=9)])
    clock.t += 1
    assert e.step(mod, None)["captured"] == 1
    clock.t += face_login._SAMPLE_GAP / 3
    assert e.step(mod, None)["captured"] == 1          # too soon after the last
    clock.t += 1
    assert e.step(mod, None)["captured"] == 1          # identical frame
    clock.t += 1
    assert e.step(mod, None)["captured"] == 2


def test_enrolment_asks_for_one_close_face(clock):
    e = face_login._Enrolment("Omri")
    mod = _stub([None, _det(rivals=1), _det(width=40), _det(seed=3)])
    clock.t += 1
    out = e.step(mod, None)
    assert out["status"] == "no_face" and out["captured"] == 0
    out = e.step(mod, None)
    assert out["hint"] == "Only one face in view, please" and out["captured"] == 0
    assert out["face_box"] is not None
    out = e.step(mod, None)
    assert out["hint"] == "Come a little closer" and out["captured"] == 0
    assert e.step(mod, None)["captured"] == 1


def test_enrolment_stops_insisting_on_an_angle(clock):
    e = face_login._Enrolment("Omri")
    # someone who keeps their head turned a little, never straight
    frames = [_det(yaw=0.2, seed=s) for s in range(20)]
    mod = _stub(frames)
    clock.t += 1
    assert e.step(mod, None)["captured"] == 0
    clock.t = e.started + face_login._ANY_ANGLE_AFTER + 1
    captured = 0
    for _ in range(8):
        clock.t += face_login._SAMPLE_GAP + 0.01
        captured = e.step(mod, None)["captured"]
    assert captured == face_login.ENROLL_SAMPLES
    assert e.best is not None                           # still a photo for the list


# ── learning from sign-ins ───────────────────────────────────────────────────

@pytest.fixture
def gallery(tmp_path, monkeypatch):
    monkeypatch.setattr(face_id, "EMBED_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(face_id, "LEARN_FILE", tmp_path / "learned.json")
    monkeypatch.setattr(face_id, "FACE_DB", tmp_path / "db")
    fid = face_id.FaceID()
    anchor = _unit(np.random.default_rng(42).normal(size=512))
    assert fid.enroll_samples("Omri", [anchor])
    return fid, anchor


def test_learn_keeps_a_new_view_of_the_enrolled_face(gallery):
    fid, anchor = gallery
    new_view = _near(anchor, 0.7, seed=1)
    assert fid.learn("Omri", new_view, 0.7)
    assert len(face_id._read_gallery(face_id.LEARN_FILE)["Omri"]) == 1
    # and a fresh FaceID sees it in the gallery
    assert len(face_id.FaceID()._gallery("Omri")) == 2


def test_learn_refuses_what_it_should(gallery):
    fid, anchor = gallery
    assert not fid.learn("Omri", _near(anchor, 0.97, 2), 0.97)     # nothing new
    assert not fid.learn("Omri", _near(anchor, 0.2, 3), 0.9)       # not this face
    assert not fid.learn("Omri", _near(anchor, 0.7, 4), 0.3)       # weak match
    assert not fid.learn("Mallory", _near(anchor, 0.7, 5), 0.9)    # not enrolled
    assert not face_id.LEARN_FILE.exists()


def test_learning_cannot_drift_away_from_enrolment(gallery):
    fid, anchor = gallery
    # each step is close to the last learned view but further from the anchor
    step = anchor
    kept = 0
    for i in range(12):
        step = _near(step, 0.8, 100 + i)
        if fid.learn("Omri", step, 0.8):
            kept += 1
    for e in fid._learned.get("Omri", []):
        assert _cos(e, anchor) >= face_id._LEARN_MIN_SIM
    assert kept < 12


def test_learned_views_are_capped(gallery):
    fid, anchor = gallery
    for i in range(face_id._MAX_LEARNED + 10):
        fid.learn("Omri", _near(anchor, 0.6, 500 + i), 0.6)
    assert len(fid._learned["Omri"]) <= face_id._MAX_LEARNED


def test_re_enrolling_keeps_learned_views(gallery):
    fid, anchor = gallery
    assert fid.learn("Omri", _near(anchor, 0.7, 9), 0.7)
    assert fid.enroll_samples("Omri", [anchor, _near(anchor, 0.9, 10)])
    assert len(face_id.FaceID()._gallery("Omri")) == 3


# ── the mesh files the page may load ─────────────────────────────────────────

def test_only_listed_mesh_files_are_served(tmp_path, monkeypatch):
    monkeypatch.setattr(face_assets, "_DIR", tmp_path)
    for name in ("../face_id.py", "face_id.py", "", "/etc/passwd"):
        assert face_assets.get(name) is None


def test_a_damaged_mesh_file_is_refused_and_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(face_assets, "_DIR", tmp_path)
    bad = tmp_path / "vision_bundle.mjs"
    bad.write_text("export default 'not the real file'")
    assert face_assets.get("vision_bundle.mjs") is None
    assert not bad.exists()


def test_a_good_mesh_file_is_served(tmp_path, monkeypatch):
    monkeypatch.setattr(face_assets, "_DIR", tmp_path)
    data = b"pretend model"
    import hashlib
    monkeypatch.setitem(face_assets._FILES, "face_landmarker.task",
                        (None, hashlib.sha256(data).hexdigest(), "application/octet-stream"))
    (tmp_path / "face_landmarker.task").write_bytes(data)
    assert face_assets.get("face_landmarker.task") == (data, "application/octet-stream")


# ── the scan page ────────────────────────────────────────────────────────────

def test_scan_page_keeps_its_contract():
    html = (ROOT / "web_chat" / "scan.html").read_text(encoding="utf-8")
    for call in ("face_scan", "face_confirmed", "scan_cancel", "scan_done", "scan_status"):
        assert f'"{call}"' in html, call
    # there is always a way past the camera
    assert 'id="skip"' in html and "usePassword()" in html
    assert 'e.key === "Escape"' in html
    # one lucky frame can't sign anyone in
    assert "hits >= 2" in html
    # the mesh loads only from the scanner's own server, never a CDN
    assert 'const MP = "/mp"' in html
    assert "cdn." not in html and "unpkg" not in html and "googleapis" not in html


def test_scan_page_only_asks_for_listed_files():
    html = (ROOT / "web_chat" / "scan.html").read_text(encoding="utf-8")
    assert 'MP + "/vision_bundle.mjs"' in html
    assert 'MP + "/face_landmarker.task"' in html
    for name in ("vision_bundle.mjs", "face_landmarker.task",
                 "vision_wasm_internal.js", "vision_wasm_internal.wasm",
                 "vision_wasm_nosimd_internal.js", "vision_wasm_nosimd_internal.wasm"):
        assert name in face_assets._FILES
