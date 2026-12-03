"""
gesture_scan.py — Project G.I.L.

Turns the camera's noisy frame-by-frame guesses into one deliberate decision.

A hand on its way to a gesture passes through other shapes (making "call me" from
an open hand reads as fist, peace, point…), so acting on every shape that lingers
a moment makes things fire that nobody meant. Instead G.I.L. *scans*:

  - a hand that just appeared gets a moment to settle before anything is judged
  - a gesture must be held steady — same shape, hand not drifting — for its whole
    scan time before it counts, and a flicker of another shape doesn't reset it
  - once something runs, everything pauses for a beat (the hand relaxing back
    through other shapes can't trigger more), and the same gesture can't run
    again until the hand has really changed or left. Volume is the exception:
    holding thumbs up keeps turning it up.

Pure logic — no camera, no clock of its own — so it can be tested exactly.
"""

from __future__ import annotations

import math

# ── How long each gesture is scanned before it runs, at the "normal" pace (seconds) ──
HOLD_SECONDS: dict = {
    "thumbs_up":   0.8,
    "thumbs_down": 0.8,
    "fist":        0.9,
    "open_hand":   1.0,
    "peace":       0.9,
    "three_up":    0.9,
    "call_me":     0.9,
    "rock_on":     1.1,
    # cursor mode: starting it is deliberate; inside it, leaving and right-clicking are too
    "index_point": 0.8,
    "fist_cursor": 0.7,
    "peace_cursor": 0.7,
    # two hands
    "fist_fist":     1.3,
    "thumbs_thumbs": 1.3,
    "hands_hands":   1.3,
}
MIN_SECONDS = 0.45

#: Two-hand gestures, by the (sorted) pair of shapes the camera sees.
COMBOS: dict = {
    ("fist", "fist"):             "fist_fist",
    ("thumbs_up", "thumbs_up"):   "thumbs_thumbs",
    ("open_hand", "open_hand"):   "hands_hands",
}

#: Quick actions that make sense to repeat while the gesture is still held.
REPEATABLE = {"volume_up": 0.9, "volume_down": 0.9}


def hold_seconds(gesture: str, scale: float = 1.0) -> float:
    """Scan time for one gesture, after the user's pace setting (quick / normal / careful)."""
    base = HOLD_SECONDS.get(gesture, 1.0)
    return round(max(MIN_SECONDS, base * scale), 2)


def combo_id(g1: str | None, g2: str | None) -> str | None:
    """The two-hand gesture these two shapes make, if they make one."""
    if not g1 or not g2:
        return None
    return COMBOS.get(tuple(sorted((g1, g2))))


class Scan:
    """Feed it one frame at a time; ask it whether the current shape has earned its action."""

    GRACE   = 0.20     # a different shape for less than this is a flicker, not a change
    SETTLE  = 0.35     # a hand that just appeared isn't judged yet
    GONE    = 0.50     # no hand for this long and the next one is a fresh start
    MOVE    = 0.10     # how far the hand may drift (fraction of the picture) while it holds a shape
    PAUSE   = 1.20     # after something runs, nothing else may start scanning for this long
    REARM   = 0.70     # the shape that ran must be gone this long before it can run again

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.label = None            # the shape the hand is holding (None = a hand, but no gesture)
        self.since = 0.0             # when it started being held
        self.anchor = None           # where the hand was then
        self.hand_since = None       # when the current hand appeared
        self.last_hand = -1e9
        self.lock_until = 0.0
        self.fired = None            # the shape that last ran, until the hand has really moved on
        self.fired_at = 0.0
        self._d_label = None         # a different shape seen, not yet believed
        self._d_since = 0.0
        self._d_pos = None

    # ── frames in ─────────────────────────────────────────────────────────────

    def feed(self, now: float, label, hand: bool = True, pos=None) -> None:
        """One camera frame. `label` is what the camera calls the shape (or None); `pos` is
        where the hand is, as fractions of the picture."""
        if not hand:
            if self.hand_since is not None and now - self.last_hand > self.GONE:
                lock, self.lock_until = self.lock_until, 0.0
                self.reset()                            # the hand left: whatever it was doing is over…
                self.lock_until = lock                  # …but the pause after an action still runs out
            return
        if self.hand_since is None or now - self.last_hand > self.GONE:
            self.hand_since = now                       # a hand just appeared
            self.label, self.since, self.anchor = label, now, pos
            self._d_label = None
            self.fired = None
        self.last_hand = now

        if label == self.label:
            self._d_label = None
        else:
            if self._d_label != label:
                self._d_label, self._d_since, self._d_pos = label, now, pos
            if now - self._d_since >= self.GRACE:       # it's staying different — believe it
                self.label, self.since, self.anchor = label, self._d_since, self._d_pos
                self._d_label = None

        if (self.label == label and pos is not None and self.anchor is not None
                and math.hypot(pos[0] - self.anchor[0], pos[1] - self.anchor[1]) > self.MOVE):
            self.since, self.anchor = now, pos          # the hand is travelling — start the hold over

        if self.fired is not None and self.label != self.fired and now - self.since >= self.REARM:
            self.fired = None                           # really moved on — the next one may run

    # ── questions ─────────────────────────────────────────────────────────────

    def held(self, now: float) -> float:
        """Seconds the current shape has been held steadily, not counting the settle
        time after a hand appears or the pause after something ran."""
        if self.hand_since is None:
            return 0.0
        start = max(self.since, self.hand_since + self.SETTLE, self.lock_until)
        return max(0.0, now - start)

    def settling(self, now: float) -> bool:
        return self.hand_since is not None and now < self.hand_since + self.SETTLE

    def locked(self, now: float) -> bool:
        return now < self.lock_until

    def progress(self, now: float, need: float) -> float:
        if self.label is None or need <= 0:
            return 0.0
        if self.fired == self.label:
            return 1.0
        return max(0.0, min(1.0, self.held(now) / need))

    def ready(self, now: float, need: float, repeat_every: float | None = None) -> bool:
        """Has this shape been scanned long enough to run? Once true, call fire()."""
        if self.label is None or self.hand_since is None:
            return False
        if self.fired == self.label:
            return bool(repeat_every) and now - self.fired_at >= repeat_every and self.since <= self.fired_at
        return now >= self.lock_until and self.held(now) >= need

    def fire(self, now: float, pause: float | None = None) -> None:
        """Record that the current shape ran."""
        self.fired = self.label
        self.fired_at = now
        self.lock_until = now + (self.PAUSE if pause is None else pause)
