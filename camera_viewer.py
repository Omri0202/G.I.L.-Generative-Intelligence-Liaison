"""
camera_viewer.py -- G.I.L. Vision feed + Real-Time Gesture Detection.
Runs standalone (no tkinter), as its own process.

Two ways to run:
  windowed  (eyes.py, "open camera")  -- the "G.I.L. Vision" window: camera feed
            with hand landmarks, face recognition overlay and a gesture guide.
  --headless (gesture_service.py, "turn on gestures") -- no window at all. It
            only watches for gestures, and shows nothing but G.I.L.'s on-screen
            badge. Add --parent <pid> and it quits when G.I.L. does.

Outputs:
  FRAME_FILE    -- latest JPEG (for eyes.py identify), written every 0.4 s
  GESTURE_FILE  -- current gesture state JSON, written every frame
  STATUS_FILE   -- what the viewer is doing: starting / model / ready / error
  PREVIEW_FILE  -- the annotated frame the gesture setup shows, written only
                   while PREVIEW_FLAG is being touched (i.e. the setup is open)
  RESULT_FILE   -- last fired action result (written by gestures.py, read here)
"""

import cv2
import os
import sys
import json
import time
import threading
import tempfile
import ctypes
import numpy as np
from pathlib import Path

_TMP         = Path(tempfile.gettempdir())
FRAME_FILE   = _TMP / "gil_cam_frame.jpg"
GESTURE_FILE = _TMP / "gil_gesture_state.json"
FACE_FILE    = _TMP / "gil_face_state.json"
KILL_FILE    = _TMP / "gil_cam_kill.txt"
RESULT_FILE  = _TMP / "gil_gesture_result.json"
STATUS_FILE  = _TMP / "gil_gesture_status.json"
PREVIEW_FILE = _TMP / "gil_gesture_preview.jpg"
PREVIEW_FLAG = _TMP / "gil_gesture_preview.flag"
REC_CTL      = _TMP / "gil_gesture_record.json"     # {"id", "until"} while the Hand check page is recording a pose
REC_OUT      = _TMP / "gil_gesture_record.jsonl"    # one line per frame: what the model saw and what we made of it

HEADLESS     = "--headless" in sys.argv
try:
    PARENT_PID = int(sys.argv[sys.argv.index("--parent") + 1])
except (ValueError, IndexError):
    PARENT_PID = 0

WIN_NAME     = "G.I.L. Vision"
STARTUP_SEC  = 3.0
DISPLAY_W    = 640
DISPLAY_H    = 480
SIDEBAR_W    = 232
WIN_W        = DISPLAY_W + SIDEBAR_W   # 872

_MODEL_FILE = Path(__file__).parent / "data" / "hand_landmarker.task"
_MODEL_URL  = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task"
)


def _status(phase, msg=""):
    """Tell G.I.L. what the viewer is doing (it shows it on the badge)."""
    try:
        tmp = STATUS_FILE.with_name("gil_gesture_status_tmp.json")
        tmp.write_text(json.dumps({"phase": phase, "msg": msg, "pid": os.getpid(),
                                   "headless": HEADLESS, "ts": time.time()}))
        tmp.replace(STATUS_FILE)
    except Exception:
        pass


def _parent_alive():
    """False once the G.I.L. that started a headless viewer has gone."""
    if not PARENT_PID:
        return True
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, PARENT_PID)  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259                                           # STILL_ACTIVE
    except Exception:
        return True


# One headless viewer is enough, and two would fight over the camera.
if HEADLESS:
    try:
        if time.time() - FRAME_FILE.stat().st_mtime < 1.5:
            print("[G.I.L. VISION] Another viewer is already running.")
            sys.exit(0)
    except OSError:
        pass

_status("starting")

# ---- Camera init (FIRST -- so GIL's watcher sees frames immediately) --------

def _open_camera(tries=8, pause=0.5):
    """Open the webcam. Right after another run (or app) lets go of it Windows can
    take a moment to hand it over, so a few quick retries beat failing at once."""
    for attempt in range(tries):
        for args in ((0, cv2.CAP_DSHOW), (0,)):
            cam = cv2.VideoCapture(*args)
            if cam.isOpened():
                return cam
            cam.release()
        if attempt == 0:
            _status("starting", "Waiting for the camera…")
        time.sleep(pause)
    return None


cap = _open_camera()
if cap is None:
    print("[G.I.L. VISION] No camera found.")
    _status("error", "No camera found, or another app is using it.")
    sys.exit(1)

cap.set(cv2.CAP_PROP_FRAME_WIDTH,  DISPLAY_W)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, DISPLAY_H)
cap.set(cv2.CAP_PROP_FPS, 30)

for _ in range(3):
    cap.read()

_ret0, _f0 = cap.read()
if _ret0 and _f0 is not None:
    try:
        cv2.imwrite(str(FRAME_FILE), _f0, [cv2.IMWRITE_JPEG_QUALITY, 88])
    except Exception:
        pass

# ---- Window setup -- show first frame immediately to avoid black flash -------

_sw = ctypes.windll.user32.GetSystemMetrics(0)
_sh = ctypes.windll.user32.GetSystemMetrics(1)

if not HEADLESS:
    cv2.namedWindow(WIN_NAME, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WIN_NAME, WIN_W, DISPLAY_H)
    cv2.moveWindow(WIN_NAME, (_sw - WIN_W) // 2, (_sh - DISPLAY_H) // 2)

    if _ret0 and _f0 is not None:
        _init_canvas = np.zeros((DISPLAY_H, WIN_W, 3), dtype=np.uint8)
        _init_canvas[:, :DISPLAY_W] = cv2.flip(_f0, 1)
        _init_canvas[:, DISPLAY_W:] = (27, 22, 21)          # G.I.L. page colour
        cv2.imshow(WIN_NAME, _init_canvas)
        cv2.waitKey(1)

# ---- Gesture bindings (hot-reloaded in main loop) ---------------------------
# What each gesture does is chosen in the gesture setup and stored by
# gesture_catalog — the sidebar shows those choices, live.

sys.path.insert(0, str(Path(__file__).parent))
try:
    import gesture_catalog as _catalog
except Exception:                       # the viewer must still run without it
    _catalog = None

_GESTURE_CONFIG = {}

def _load_gesture_config():
    global _GESTURE_CONFIG
    if _catalog is None:
        return
    try:
        _GESTURE_CONFIG = _catalog.bindings()
    except Exception:
        pass

_load_gesture_config()

# ---- MediaPipe model -- loaded in background thread -------------------------

_landmarker      = None
_GESTURE_ENABLED = False
_model_lock      = threading.Lock()

def _load_model():
    global _landmarker, _GESTURE_ENABLED
    _status("model")
    try:
        import mediapipe as mp
        from mediapipe.tasks import python as _mp_py
        from mediapipe.tasks.python import vision as _mp_vis

        if not _MODEL_FILE.exists():
            try:
                import urllib.request
                _MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
                print("[G.I.L. VISION] Downloading hand landmarker model (~8 MB)...")
                _status("model", "Downloading the hand model (8 MB, once)…")
                urllib.request.urlretrieve(_MODEL_URL, _MODEL_FILE)
                print("[G.I.L. VISION] Model downloaded.")
            except Exception as dl_exc:
                print("[G.I.L. VISION] Model download failed: " + str(dl_exc))
                _status("error", "Couldn't download the hand model — check the internet connection.")
                return

        base = _mp_py.BaseOptions(model_asset_path=str(_MODEL_FILE))
        opts = _mp_vis.HandLandmarkerOptions(
            base_options=base,
            num_hands=2,
            min_hand_detection_confidence=0.60,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            running_mode=_mp_vis.RunningMode.VIDEO,
        )
        lm = _mp_vis.HandLandmarker.create_from_options(opts)
        with _model_lock:
            _landmarker      = lm
            _GESTURE_ENABLED = True
        print("[G.I.L. VISION] Hand landmarker ready.")
        _status("ready")
    except Exception as exc:
        print("[G.I.L. VISION] MediaPipe load failed: " + str(exc))
        _status("error", "The hand-detection model couldn't start.")

threading.Thread(target=_load_model, daemon=True, name="GIL-ModelLoad").start()

# ---- Face recognition -- background thread at 2 fps -------------------------

_face_result = {
    "status":        "idle",
    "name":          None,
    "confidence":    0.0,
    "face_box":      None,
    "result_ts":     0.0,
    "result_status": None,
    "result_name":   None,
    "result_box":    None,
}
_face_lock   = threading.Lock()
_raw_lock    = threading.Lock()
_latest_raw  = [None]

def _face_loop():
    try:
        from face_id import FaceID
        fid = FaceID()
        print("[G.I.L. VISION] Face recognition ready.")
    except Exception as exc:
        print("[G.I.L. VISION] Face recognition unavailable: " + str(exc))
        return

    last_result_status = None
    result_ts          = 0.0
    last_face_ts       = 0.0
    no_face_since      = 0.0

    while True:
        time.sleep(0.5)
        with _raw_lock:
            frame = _latest_raw[0]
        if frame is None:
            continue

        with _face_lock:
            _face_result["status"] = "scanning"

        try:
            result = fid.identify(frame)
        except Exception:
            continue

        now = time.time()

        if result["face_box"] is not None:
            last_face_ts  = now
            no_face_since = 0.0
            cur_box       = result["face_box"]
        else:
            if no_face_since == 0.0:
                no_face_since = now
            if now - no_face_since > 2.0:
                result_ts          = 0.0
                last_result_status = None
            cur_box = None

        if result["status"] in ("match", "unknown"):
            if result["status"] != last_result_status:
                result_ts = now
            last_result_status = result["status"]
            result_box  = result["face_box"] or cur_box
            result_name = result["name"]
            result_stat = result["status"]
        else:
            result_box  = _face_result.get("result_box")
            result_name = _face_result.get("result_name")
            result_stat = _face_result.get("result_status")

        with _face_lock:
            _face_result.update({
                "status":        result["status"],
                "name":          result["name"],
                "confidence":    result["confidence"],
                "face_box":      cur_box,
                "result_ts":     result_ts,
                "result_status": result_stat,
                "result_name":   result_name,
                "result_box":    result_box,
            })

        try:
            tmp = FACE_FILE.with_name("gil_face_tmp.json")
            tmp.write_text(json.dumps({
                "name":       result_name,
                "confidence": result["confidence"],
                "status":     result_stat or result["status"],
                "ts":         now,
            }))
            tmp.replace(FACE_FILE)
        except Exception:
            pass

if not HEADLESS:                    # gestures alone don't need to know whose face it is
    threading.Thread(target=_face_loop, daemon=True, name="GIL-FaceRecog").start()

# ---- Gesture classifier ------------------------------------------------------

def _ext(lm, tip, pip_j):
    """Is this finger straightened out? Judged along the hand's own axis (wrist → middle
    knuckle) rather than 'higher in the picture', so it holds whichever way the hand is turned:
    a thumbs-down fist is not an open hand. For an upright hand it's the same as tip-above-joint."""
    ux, uy = lm[9].x - lm[0].x, lm[9].y - lm[0].y
    n = (ux * ux + uy * uy) ** 0.5 or 1e-6
    return ((lm[tip].x - lm[pip_j].x) * ux + (lm[tip].y - lm[pip_j].y) * uy) / n > 0

def _dist2d(lm, a, b):
    return ((lm[a].x - lm[b].x) ** 2 + (lm[a].y - lm[b].y) ** 2) ** 0.5

def classify_gesture(lm):
    """lm: list[NormalizedLandmark] (21 items). Returns (name|None, cx, cy)."""
    idx = _ext(lm, 8,  6)
    mid = _ext(lm, 12, 10)
    rng = _ext(lm, 16, 14)
    pnk = _ext(lm, 20, 18)

    # Every distance is measured in "palms" (wrist → middle knuckle), so a hand far from the
    # camera is judged the same as one close up. (Raw picture distances made a small hand's
    # loose fist read as a pinch, and its resting thumb as a thumbs-up.)
    palm     = _dist2d(lm, 0, 9) or 1e-6
    pinch    = _dist2d(lm, 4, 8) / palm
    tip_over_wrist = (lm[0].y - lm[4].y) / palm        # + thumb tip above the wrist
    tip_over_knuckle = (lm[5].y - lm[4].y) / palm      # + thumb tip above the index knuckle

    # Thumbs up: fingers curled and the thumb sticking up past the knuckles.
    # A fist's thumb rests on the fingers, at or below knuckle height.
    thumb_up_dir = tip_over_knuckle > 0.20 and tip_over_wrist > 0.50
    # Thumbs down: fingers curled and the thumb clearly hanging below the wrist.
    thumb_dn_dir = tip_over_wrist < -0.20 and tip_over_knuckle < -0.30

    cx = lm[5].x
    cy = lm[8].y
    none_up = not (idx or mid or rng or pnk)

    if pinch < 0.20:                                    # the two fingertips actually touching (a resting fist's thumb sits at ~0.25)
        return "pinch", cx, cy
    if none_up and thumb_up_dir:
        return "thumbs_up", cx, cy
    if none_up and thumb_dn_dir:
        return "thumbs_down", cx, cy
    if none_up:
        return "fist", cx, cy
    if idx and mid and rng and pnk:
        return "open_hand", cx, cy
    if idx and not mid and not rng and not pnk:
        return "index_point", cx, cy
    if idx and not mid and not rng and pnk:
        return "rock_on", cx, cy
    if idx and mid and not rng and not pnk:
        return "peace", cx, cy
    if idx and mid and rng and not pnk:
        return "three_up", cx, cy
    if not idx and not mid and not rng and pnk:
        return "call_me", cx, cy
    return None, cx, cy

# ---- Drawing helpers: G.I.L.'s own look ---------------------------------------
# The same palette as the chat and the gesture setup, drawn with PIL so the text
# is Segoe UI instead of OpenCV's stroked font.

from PIL import Image, ImageDraw, ImageFont

_C = {
    "page": (21, 22, 27), "side": (25, 26, 33), "surf": (31, 33, 43),
    "border": (40, 43, 54), "txt": (233, 234, 242), "muted": (120, 125, 145),
    "dim": (155, 160, 180), "accent": (88, 196, 221), "purple": (167, 139, 250),
    "ok": (74, 222, 128), "fail": (248, 113, 113),
}

_fonts = {}

def _font(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        f = None
        for name in (("segoeuib.ttf" if bold else "segoeui.ttf"), "arial.ttf"):
            try:
                f = ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        _fonts[key] = f or ImageFont.load_default()
    return _fonts[key]

def _fit(draw, text, font, width):
    """Shorten text with an ellipsis so it fits `width` pixels."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"

def _diamond(draw, cx, cy, r, fill):
    """G.I.L.'s ◈ mark, drawn rather than typed (no font has to carry it)."""
    draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=fill)
    draw.polygon([(cx, cy - r // 2), (cx + r // 2, cy), (cx, cy + r // 2), (cx - r // 2, cy)],
                 fill=_C["side"])

_NAMES = {
    "thumbs_up": "Thumbs up", "thumbs_down": "Thumbs down", "open_hand": "Open hand",
    "fist": "Fist", "peace": "Peace", "three_up": "Three fingers", "rock_on": "Rock on",
    "call_me": "Call me", "index_point": "Point (cursor)", "pinch": "Pinch (click)",
}
_ORDER = ["thumbs_up", "thumbs_down", "open_hand", "fist", "peace", "three_up", "rock_on", "call_me"]

_HOLD_FRAMES_DISPLAY = {
    "peace": 15, "thumbs_up": 15, "thumbs_down": 15,
    "fist": 15, "open_hand": 18, "three_up": 15, "call_me": 15,
    "rock_on": 20,
}

def _need(gesture):
    base = _HOLD_FRAMES_DISPLAY.get(gesture)
    if not base:
        return None
    try:
        return max(4, round(base * _catalog.hold_scale()))
    except Exception:
        return base

def _action_label(gid):
    b = _GESTURE_CONFIG.get(gid) or {}
    return b.get("label") or "—"

_HAND_CONNECTIONS = [
    (0,1),(1,2),(2,3),(3,4),
    (0,5),(5,6),(6,7),(7,8),
    (0,9),(9,10),(10,11),(11,12),
    (0,13),(13,14),(14,15),(15,16),
    (0,17),(17,18),(18,19),(19,20),
    (5,9),(9,13),(13,17),
]

# OpenCV draws in BGR
_BGR_ACCENT, _BGR_PURPLE = (221, 196, 88), (250, 139, 167)

def _draw_hand(frame, lm, second=False):
    h, w = frame.shape[:2]
    col  = _BGR_PURPLE if second else _BGR_ACCENT
    pts  = {i: (int(lm[i].x * w), int(lm[i].y * h)) for i in range(21)}
    for a, b in _HAND_CONNECTIONS:
        cv2.line(frame, pts[a], pts[b], col, 2, cv2.LINE_AA)
    for i, pt in pts.items():
        r = 5 if i in (4, 8, 12, 16, 20) else 3
        cv2.circle(frame, pt, r, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(frame, pt, r, col, 1, cv2.LINE_AA)

def _to_pil(bgr):
    return Image.fromarray(bgr[:, :, ::-1])

def _to_bgr(img):
    return np.ascontiguousarray(np.asarray(img.convert("RGB"))[:, :, ::-1])

def _overlay_hud(display, gesture, progress, ready, mode_text=None, combo_line=None):
    """The status chip (top-left) and the gesture readout (bottom) on the camera feed."""
    base = _to_pil(display).convert("RGBA")
    ov   = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d    = ImageDraw.Draw(ov)
    w, h = base.size

    # status chip
    label = mode_text or ("Gestures on" if ready else "Loading…")
    f     = _font(13, True)
    tw    = int(d.textlength(label, font=f))
    d.rounded_rectangle((12, 12, 12 + tw + 42, 44), 16, fill=(21, 22, 27, 205),
                        outline=_C["border"] + (255,))
    dot = _C["ok"] if ready else (251, 191, 36)
    d.ellipse((24, 24, 34, 34), fill=dot + (255,))
    d.text((42, 28), label, font=f, fill=_C["txt"] + (255,), anchor="lm")

    # gesture readout
    if combo_line or gesture in _NAMES:
        if combo_line:
            line, progress = combo_line, None
        else:
            name   = _NAMES[gesture]
            action = _action_label(gesture) if gesture in _ORDER else None
            line   = name if not action else f"{name}  →  {action}"
        f2     = _font(15, True)
        tw2    = int(d.textlength(line, font=f2))
        x0     = (w - tw2) // 2 - 18
        d.rounded_rectangle((x0, h - 74, x0 + tw2 + 36, h - 28), 18, fill=(21, 22, 27, 215),
                            outline=_C["border"] + (255,))
        d.text((w // 2, h - 51), line, font=f2, fill=_C["txt"] + (255,), anchor="mm")
        if progress is not None:
            bx0, bx1, by = x0 + 14, x0 + tw2 + 22, h - 34
            d.rounded_rectangle((bx0, by, bx1, by + 3), 2, fill=_C["border"] + (255,))
            if progress > 0:
                col = _C["ok"] if progress >= 1.0 else _C["accent"]
                d.rounded_rectangle((bx0, by, bx0 + max(4, int((bx1 - bx0) * progress)), by + 3),
                                    2, fill=col + (255,))
    return _to_bgr(Image.alpha_composite(base, ov))

_sidebar_cache = {"key": None, "img": None}

def _draw_sidebar(canvas, current_gesture, hold_count, last_result):
    """The gesture guide: what each gesture does right now, in G.I.L.'s look."""
    x0 = DISPLAY_W
    need = _need(current_gesture) if current_gesture else None
    prog = min(1.0, hold_count / need) if need else 0.0
    now  = time.time()
    res_text, res_age = (None, 99.0)
    if last_result:
        res_text, res_ts = last_result
        res_age = now - res_ts
    show_res = bool(res_text) and res_age < 4.0
    fade     = 1.0 if res_age < 2.8 else max(0.0, 1.0 - (res_age - 2.8) / 1.2)
    labels   = tuple(_action_label(g) for g in _ORDER)
    key = (current_gesture if current_gesture in _ORDER else None, int(prog * 20),
           res_text if show_res else None, int(fade * 8), labels)
    if _sidebar_cache["key"] != key:
        _sidebar_cache["key"] = key
        _sidebar_cache["img"] = _render_sidebar(key[0], prog, res_text if show_res else None, fade, labels)
    canvas[:, x0:] = _sidebar_cache["img"]

def _render_sidebar(active, prog, res_text, fade, labels):
    W, H = SIDEBAR_W, DISPLAY_H
    img = Image.new("RGB", (W, H), _C["side"])
    d   = ImageDraw.Draw(img)
    d.line((0, 0, 0, H), fill=_C["border"])

    _diamond(d, 24, 28, 9, _C["accent"])
    d.text((42, 22), "Gestures", font=_font(16, True), fill=_C["txt"], anchor="lm")
    d.text((42, 41), "Hold one for a moment to run it", font=_font(10), fill=_C["muted"], anchor="lm")

    y = 62
    for gid, label in zip(_ORDER, labels):
        on = gid == active
        if on:
            d.rounded_rectangle((10, y, W - 10, y + 36), 10, fill=_C["surf"], outline=_C["border"])
            d.rounded_rectangle((10, y + 7, 13, y + 29), 2, fill=_C["accent"])
        d.text((24, y + 11), _NAMES[gid], font=_font(12, True),
               fill=_C["txt"] if on else _C["dim"], anchor="lm")
        d.text((24, y + 26), _fit(d, label, _font(10), W - 48), font=_font(10),
               fill=_C["accent"] if on else _C["muted"], anchor="lm")
        if on and prog > 0:
            bw = int((W - 36) * prog)
            d.rounded_rectangle((18, y + 33, 18 + max(4, bw), y + 35), 1,
                                fill=_C["ok"] if prog >= 1.0 else _C["accent"])
        y += 40

    y += 6
    d.line((14, y, W - 14, y), fill=_C["border"])
    y += 10
    d.text((14, y + 6), "WITH BOTH HANDS", font=_font(9, True), fill=_C["muted"], anchor="lm")
    y += 22
    for a, b in (("Two fists", "Lock screen"), ("Two thumbs up", "Max volume"),
                 ("Two open hands", "Show desktop")):
        d.text((14, y + 6), a, font=_font(10), fill=_C["dim"], anchor="lm")
        d.text((W - 14, y + 6), b, font=_font(10), fill=_C["muted"], anchor="rm")
        y += 17

    if res_text:
        c = tuple(int(_C["side"][i] + (_C["ok"][i] - _C["side"][i]) * fade) for i in range(3))
        d.rounded_rectangle((10, H - 44, W - 10, H - 12), 10,
                            fill=tuple(int(_C["side"][i] + (30 - _C["side"][i]) * fade * 0.5) for i in range(3)),
                            outline=c)
        d.line((22, H - 28, 26, H - 24, 33, H - 33), fill=c, width=2)
        d.text((42, H - 28), _fit(d, res_text, _font(11, True), W - 64), font=_font(11, True),
               fill=c, anchor="lm")
    else:
        d.text((14, H - 26), "Say “gesture setup” to change these", font=_font(9),
               fill=_C["muted"], anchor="lm")
    return _to_bgr(img)

# ---- Face recognition overlay -----------------------------------------------

_RESULT_HOLD = 2.8

def _draw_face_overlay(frame, face_result, tick):
    import math, random

    now           = time.time()
    h, w          = frame.shape[:2]
    status        = face_result.get("status", "idle")
    result_ts     = float(face_result.get("result_ts", 0.0))
    result_status = face_result.get("result_status")
    result_name   = face_result.get("result_name") or ""
    result_box    = face_result.get("result_box")
    scan_box      = face_result.get("face_box")

    in_result_window = (
        result_status in ("match", "unknown")
        and result_ts > 0
        and (now - result_ts) < _RESULT_HOLD
    )
    in_scan = status == "scanning" and scan_box is not None and result_ts == 0.0

    if not in_result_window and not in_scan:
        return

    if in_scan:
        fx, fy, fw, fh = scan_box
        fx = max(0, fx); fy = max(0, fy)
        fw = min(fw, w - fx); fh = min(fh, h - fy)
        if fw < 10 or fh < 10:
            return

        col = (0, 220, 255)
        rng = random.Random(tick // 5)
        for _ in range(12):
            px = fx + rng.randint(4, max(5, fw - 4))
            py = fy + rng.randint(4, max(5, fh - 4))
            a  = rng.random()
            cv2.circle(frame, (px, py), rng.randint(1, 3),
                       tuple(int(c * a) for c in col), -1, cv2.LINE_AA)

        raw_pos  = (tick * 5) % (fh * 2)
        scan_off = raw_pos if raw_pos < fh else fh * 2 - raw_pos
        scan_y   = max(fy, min(fy + fh - 1, fy + int(scan_off)))
        for trail in range(20):
            ty = scan_y - trail
            if fy <= ty <= fy + fh:
                a  = max(0.0, (1.0 - trail / 20.0) ** 1.4)
                tc = tuple(int(c * a) for c in col)
                cv2.line(frame, (fx, ty), (fx + fw, ty), tc, 1)
        cv2.line(frame, (fx, scan_y), (fx + fw, scan_y), (230, 245, 255), 1)

        blen = max(8, int(min(fw, fh) * 0.22 * min(1.0, tick / 20.0)))
        for cx2, cy2, dx1, dy1, dx2, dy2 in [
            (fx,      fy,       1, 0,  0,  1),
            (fx+fw,   fy,      -1, 0,  0,  1),
            (fx,      fy+fh,    1, 0,  0, -1),
            (fx+fw,   fy+fh,   -1, 0,  0, -1),
        ]:
            e1 = (cx2 + dx1*blen, cy2 + dy1*blen)
            e2 = (cx2 + dx2*blen, cy2 + dy2*blen)
            cv2.line(frame, (cx2, cy2), e1, (50, 100, 130), 4, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e2, (50, 100, 130), 4, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e1, col, 2, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e2, col, 2, cv2.LINE_AA)

        cx_c, cy_c = fx + fw // 2, fy + fh // 2
        cv2.line(frame, (cx_c-6, cy_c), (cx_c+6, cy_c), col, 1, cv2.LINE_AA)
        cv2.line(frame, (cx_c, cy_c-6), (cx_c, cy_c+6), col, 1, cv2.LINE_AA)

        dots  = "." * ((tick // 8) % 4)
        atxt  = "ANALYZING" + dots
        (aw, ah), _ = cv2.getTextSize(atxt, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
        ax = fx + (fw - aw) // 2
        ay = fy + fh + ah + 8
        if ay < h - 4:
            cv2.putText(frame, atxt, (ax+1, ay+1),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0,0,0), 2, cv2.LINE_AA)
            cv2.putText(frame, atxt, (ax, ay),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.48, col, 1, cv2.LINE_AA)
        return

    if in_result_window and result_box:
        fx, fy, fw, fh = result_box
        fx = max(0, fx); fy = max(0, fy)
        fw = min(fw, w - fx); fh = min(fh, h - fy)
        if fw < 10 or fh < 10:
            return

        elapsed   = now - result_ts
        col       = (70, 255, 110) if result_status == "match" else (40, 60, 255)

        if elapsed < 0.15:
            alpha = elapsed / 0.15
        elif elapsed > _RESULT_HOLD - 0.5:
            alpha = max(0.0, (_RESULT_HOLD - elapsed) / 0.5)
        else:
            alpha = 1.0

        if alpha <= 0:
            return

        if elapsed < 0.15:
            fl = frame.copy()
            cv2.rectangle(fl, (fx, fy), (fx+fw, fy+fh), col, -1)
            cv2.addWeighted(fl, 0.30 * alpha, frame, 1.0 - 0.30 * alpha, 0, frame)

        blen    = max(8, int(min(fw, fh) * 0.22))
        bright  = tuple(min(255, int(c * alpha)) for c in col)
        dim_col = tuple(max(0, int(c * 0.25 * alpha)) for c in col)
        for cx2, cy2, dx1, dy1, dx2, dy2 in [
            (fx,      fy,       1, 0,  0,  1),
            (fx+fw,   fy,      -1, 0,  0,  1),
            (fx,      fy+fh,    1, 0,  0, -1),
            (fx+fw,   fy+fh,   -1, 0,  0, -1),
        ]:
            e1 = (cx2 + dx1*blen, cy2 + dy1*blen)
            e2 = (cx2 + dx2*blen, cy2 + dy2*blen)
            cv2.line(frame, (cx2, cy2), e1, dim_col, 5, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e2, dim_col, 5, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e1, bright, 2, cv2.LINE_AA)
            cv2.line(frame, (cx2, cy2), e2, bright, 2, cv2.LINE_AA)

        rlabel = result_name.upper() if result_status == "match" else "UNIDENTIFIED"
        scale  = 0.82
        thick2 = 2
        (lw, lh2), _ = cv2.getTextSize(rlabel, cv2.FONT_HERSHEY_SIMPLEX, scale, thick2)
        lx = fx + (fw - lw) // 2
        ly = fy - 14
        if ly < lh2 + 6:
            ly = fy + fh + lh2 + 18
        glow = tuple(max(0, int(c * 0.35 * alpha)) for c in col)
        for g in (3, 2):
            cv2.putText(frame, rlabel, (lx-g, ly-g),
                        cv2.FONT_HERSHEY_SIMPLEX, scale, glow, thick2+g*2, cv2.LINE_AA)
        cv2.putText(frame, rlabel, (lx+1, ly+1),
                    cv2.FONT_HERSHEY_SIMPLEX, scale, (0,0,0), thick2+1, cv2.LINE_AA)
        cv2.putText(frame, rlabel, (lx, ly),
                    cv2.FONT_HERSHEY_SIMPLEX, scale, bright, thick2, cv2.LINE_AA)

        sub = "IDENTITY CONFIRMED" if result_status == "match" else "IDENTITY UNKNOWN"
        sub_col = tuple(max(0, int(c * 0.65 * alpha)) for c in col)
        (sw_t, _), _ = cv2.getTextSize(sub, cv2.FONT_HERSHEY_SIMPLEX, 0.36, 1)
        cv2.putText(frame, sub, (fx + (fw-sw_t)//2, ly + 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.36, sub_col, 1, cv2.LINE_AA)

# ---- Hand check recording ----------------------------------------------------

_rec = {"ctl": None, "checked": 0.0}

def _record_frame(now, lm, label):
    """While the Hand check page is recording a pose, log each frame: the 21 landmarks
    (or None when no hand was found) and the gesture we classified them as."""
    if now - _rec["checked"] > 0.1:
        _rec["checked"] = now
        try:
            _rec["ctl"] = json.loads(REC_CTL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _rec["ctl"] = None
    ctl = _rec["ctl"]
    if not ctl or now > float(ctl.get("until", 0)):
        return
    row = {"id": ctl.get("id"), "t": round(now, 3), "label": label,
           "lm": [[round(p.x, 4), round(p.y, 4), round(p.z, 4)] for p in lm] if lm else None}
    try:
        with open(REC_OUT, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass

# ---- Result file reader ------------------------------------------------------

def _read_result():
    try:
        data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
        return data.get("text", ""), data.get("ts", 0.0)
    except Exception:
        return None

# ---- Main loop ---------------------------------------------------------------

start_time        = time.time()
last_frame_save   = 0.0
last_gesture_save = 0.0
last_config_check = 0.0
last_preview      = 0.0
last_pv_check     = 0.0
last_parent_check = 0.0
want_preview      = False
_brought_to_front = False
_frame_ts_ms      = 0
_anim_tick        = 0
_last_hand_at     = time.time()
_skip_toggle      = False

_hold_gesture = None
_hold_count   = 0

_COMBO_LINES = {
    "fist/fist":           "Two fists  →  Lock screen",
    "thumbs_up/thumbs_up": "Two thumbs up  →  Max volume",
    "open_hand/open_hand": "Two open hands  →  Show desktop",
}

_last_good_read = time.time()

while True:
    if KILL_FILE.exists():
        try:
            KILL_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        break

    ret, raw_frame = cap.read()
    if not ret:
        if time.time() - _last_good_read > 6.0:        # opened, but no pictures: let G.I.L. start us afresh
            print("[G.I.L. VISION] The camera stopped sending pictures.")
            _status("error", "The camera stopped sending pictures.")
            break
        time.sleep(0.05)
        continue
    _last_good_read = time.time()

    now = time.time()

    if HEADLESS and now - last_parent_check > 1.0:
        last_parent_check = now
        if not _parent_alive():
            break                              # G.I.L. closed — don't hold the camera

    # The setup page asks for a preview by touching PREVIEW_FLAG
    if now - last_pv_check > 0.5:
        last_pv_check = now
        try:
            want_preview = now - PREVIEW_FLAG.stat().st_mtime < 4.0
        except OSError:
            want_preview = False

    # Nobody in front of the camera: look half as often, and the CPU rests
    if HEADLESS and not want_preview and now - _last_hand_at > 3.0:
        _skip_toggle = not _skip_toggle
        if _skip_toggle:
            if now - last_gesture_save > 0.1:
                try:
                    tmp_g = GESTURE_FILE.with_name("gil_gesture_tmp.json")
                    tmp_g.write_text(json.dumps({"gesture": None, "gesture2": None,
                                                 "x": 0.5, "y": 0.5, "hand": False, "ts": now}))
                    tmp_g.replace(GESTURE_FILE)
                    last_gesture_save = now
                except Exception:
                    pass
            continue

    display    = cv2.flip(raw_frame, 1)
    _anim_tick += 1

    # Reload gesture config every 5 s
    if now - last_config_check > 5.0:
        _load_gesture_config()
        last_config_check = now

    # Share raw frame with face recognition thread
    if not HEADLESS:
        with _raw_lock:
            _latest_raw[0] = raw_frame.copy()

    # ---- Gesture detection --------------------------------------------------
    gesture_name  = None
    gesture2_name = None
    gx, gy        = 0.5, 0.5
    combo_line    = None
    draw_hands    = (not HEADLESS) or want_preview

    with _model_lock:
        _lm_ready = _GESTURE_ENABLED
        _lm       = _landmarker

    if _lm_ready and _lm:
        try:
            import mediapipe as mp
            rgb       = cv2.cvtColor(display, cv2.COLOR_BGR2RGB)
            mp_image  = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            _frame_ts_ms = int(now * 1000)
            result    = _lm.detect_for_video(mp_image, _frame_ts_ms)

            if result.hand_landmarks:
                _last_hand_at = now
                lm = result.hand_landmarks[0]
                if draw_hands:
                    _draw_hand(display, lm)
                gesture_name, gx, gy = classify_gesture(lm)

                if len(result.hand_landmarks) > 1:
                    lm2 = result.hand_landmarks[1]
                    if draw_hands:
                        _draw_hand(display, lm2, second=True)
                    gesture2_name, _, _ = classify_gesture(lm2)

            if gesture_name != _hold_gesture:
                _hold_gesture = gesture_name
                _hold_count   = 0
            else:
                _hold_count = min(_hold_count + 1, 999)

            if gesture_name and gesture2_name:
                combo_line = _COMBO_LINES.get("/".join(sorted([gesture_name, gesture2_name])))

            # Face overlay
            if not HEADLESS:
                with _face_lock:
                    _fr_snap = dict(_face_result)
                    if _fr_snap.get("face_box"):
                        _fr_snap["face_box"] = tuple(_fr_snap["face_box"])
                _draw_face_overlay(display, _fr_snap, _anim_tick)

            hand_visible = bool(result.hand_landmarks)
            _record_frame(now, result.hand_landmarks[0] if hand_visible else None, gesture_name)
            if hand_visible or (now - last_gesture_save > 0.1):
                try:
                    state = {
                        "gesture":  gesture_name,
                        "gesture2": gesture2_name,
                        "x": gx, "y": gy,
                        "hand": hand_visible,
                        "ts": now,
                    }
                    tmp_g = GESTURE_FILE.with_name("gil_gesture_tmp.json")
                    tmp_g.write_text(json.dumps(state))
                    tmp_g.replace(GESTURE_FILE)
                    last_gesture_save = now
                except Exception:
                    pass
        except Exception as _det_exc:
            print("[G.I.L. VISION] Detection error: " + str(_det_exc))

    # ---- Frame save for eyes.py (unmirrored) --------------------------------
    if now - last_frame_save > 0.4:
        tmp = FRAME_FILE.with_name("gil_cam_frame_tmp.jpg")
        if cv2.imwrite(str(tmp), raw_frame, [cv2.IMWRITE_JPEG_QUALITY, 88]):
            try:
                tmp.replace(FRAME_FILE)
            except Exception:
                pass
        last_frame_save = now

    # ---- Preview for the gesture setup (mirrored, landmarks drawn) ----------
    if want_preview and now - last_preview > 0.09:
        last_preview = now
        try:
            small = cv2.resize(display, (480, 360), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 72])
            if ok:
                tmp = PREVIEW_FILE.with_name("gil_gesture_preview_tmp.jpg")
                tmp.write_bytes(buf.tobytes())
                tmp.replace(PREVIEW_FILE)
        except Exception:
            pass

    if HEADLESS:
        continue

    # ---- Window: camera feed + status + gesture guide ------------------------
    _prog = None
    _need_f = _need(gesture_name) if gesture_name else None
    if _need_f:
        _prog = min(1.0, _hold_count / _need_f)
    display = _overlay_hud(display, gesture_name, _prog, _lm_ready, combo_line=combo_line)
    canvas = np.zeros((DISPLAY_H, WIN_W, 3), dtype=np.uint8)
    canvas[:, :DISPLAY_W] = display
    _draw_sidebar(canvas, gesture_name, _hold_count, _read_result())

    cv2.imshow(WIN_NAME, canvas)

    key = cv2.waitKey(1)
    if key == 27:   # Esc
        break

    if not _brought_to_front:
        _brought_to_front = True
        cv2.setWindowProperty(WIN_NAME, cv2.WND_PROP_TOPMOST, 1)
        _hwnd = ctypes.windll.user32.FindWindowW(None, WIN_NAME)
        if _hwnd:
            _u32 = ctypes.windll.user32
            _u32.ShowWindow(_hwnd, 9)
            _u32.SetWindowPos(_hwnd, -1, 0, 0, 0, 0, 0x0003 | 0x0040)
            _u32.BringWindowToTop(_hwnd)
            _u32.SetForegroundWindow(_hwnd)
            _u32.FlashWindow(_hwnd, False)

    if time.time() - start_time > STARTUP_SEC:
        try:
            if cv2.getWindowProperty(WIN_NAME, cv2.WND_PROP_VISIBLE) < 0:
                break
        except Exception:
            break

# ---- Cleanup ----------------------------------------------------------------

cap.release()
if not HEADLESS:
    cv2.destroyAllWindows()

with _model_lock:
    if _landmarker:
        _landmarker.close()

for _f in (FRAME_FILE, GESTURE_FILE, FACE_FILE, STATUS_FILE, PREVIEW_FILE):
    try:
        _f.unlink(missing_ok=True)
    except Exception:
        pass
