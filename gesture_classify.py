"""
gesture_classify.py — Project G.I.L.

Turns the 21 hand landmarks MediaPipe finds into the name of a gesture.

Pure maths — no camera, no window, no MediaPipe import — so the same file runs in the
Windows camera viewer (camera_viewer.py), the Mac camera worker (mac/camera_worker.py)
and the tests.
"""

from __future__ import annotations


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
