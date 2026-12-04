"""
mac/pointer.py — the mouse pointer, driven by the hand.

The watcher (gestures.py) was written against `pyautogui`: position(), moveTo(), mouseDown(),
mouseUp(), click(), rightClick(). `MacPointer` has the same methods on top of Quartz, so the
cursor logic is shared line for line.

Retina: Quartz events and CGDisplayBounds are in POINTS (a 2880-pixel-wide MacBook screen is
1440 points wide), and so is the pointer position. The watcher maps the hand to fractions
of the screen and multiplies by `screen_size()`, so working in points everywhere is what keeps
the pointer under the finger on a Retina display. Pixels (CGDisplayPixelsWide) would
send it twice too far.
"""

from __future__ import annotations

import time

from . import native, permissions

DOUBLE_CLICK_SECONDS = 0.45
DOUBLE_CLICK_PIXELS = 6


def screen_size() -> tuple[int, int]:
    """Width, height of the main screen in points."""
    q = native.get("Quartz")
    if q is not None:
        try:
            b = q.CGDisplayBounds(q.CGMainDisplayID())
            w, h = int(b.size.width), int(b.size.height)
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
    return 1440, 900


class MacPointer:
    """pyautogui-shaped pointer. Safe to create anywhere; does nothing useful off a Mac."""

    FAILSAFE = False          # the watcher sets these two, as it does on pyautogui
    PAUSE = 0.0

    def __init__(self, clock=time.time):
        self._clock = clock
        self._down = False
        self._last_click = (0.0, -1, -1, 0)      # time, x, y, count
        self._x, self._y = 0, 0

    # -- reading ----------------------------------------------------------------
    def position(self) -> tuple[int, int]:
        q = native.get("Quartz")
        if q is not None:
            try:
                loc = q.CGEventGetLocation(q.CGEventCreate(None))
                self._x, self._y = int(loc.x), int(loc.y)
            except Exception:
                pass
        return self._x, self._y

    def size(self) -> tuple[int, int]:
        return screen_size()

    # -- moving -----------------------------------------------------------------
    def _post(self, kind, x, y, button=0, clicks=0) -> bool:
        q = native.get("Quartz")
        if q is None:
            return False
        try:
            ev = q.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), button)
            if clicks:
                q.CGEventSetIntegerValueField(ev, q.kCGMouseEventClickState, clicks)
            q.CGEventPost(q.kCGHIDEventTap, ev)
            return True
        except Exception:
            return False

    def moveTo(self, x, y) -> None:
        self._x, self._y = int(x), int(y)
        q = native.get("Quartz")
        if q is None:
            return
        # while the button is held the Mac wants "dragged" events, or apps won't drag
        kind = q.kCGEventLeftMouseDragged if self._down else q.kCGEventMouseMoved
        self._post(kind, x, y)

    # -- clicking ---------------------------------------------------------------
    def _count(self, x, y) -> int:
        t, lx, ly, n = self._last_click
        now = self._clock()
        near = abs(x - lx) <= DOUBLE_CLICK_PIXELS and abs(y - ly) <= DOUBLE_CLICK_PIXELS
        n = n + 1 if (now - t <= DOUBLE_CLICK_SECONDS and near and n < 3) else 1
        self._last_click = (now, x, y, n)
        return n

    def mouseDown(self) -> None:
        q = native.get("Quartz")
        if q is None:
            return
        x, y = self.position()
        self._down = True
        self._post(q.kCGEventLeftMouseDown, x, y, clicks=self._count(x, y))

    def mouseUp(self) -> None:
        q = native.get("Quartz")
        if q is None:
            return
        x, y = self.position()
        n = self._last_click[3] or 1
        self._down = False
        self._post(q.kCGEventLeftMouseUp, x, y, clicks=n)

    def click(self) -> None:
        self.mouseDown()
        self.mouseUp()

    def rightClick(self) -> None:
        q = native.get("Quartz")
        if q is None:
            return
        x, y = self.position()
        self._post(q.kCGEventRightMouseDown, x, y, button=q.kCGMouseButtonRight, clicks=1)
        self._post(q.kCGEventRightMouseUp, x, y, button=q.kCGMouseButtonRight, clicks=1)


def can_control() -> tuple[bool, str]:
    """(ok, why not) — moving the pointer needs Accessibility."""
    if permissions.accessibility_status() == permissions.GRANTED:
        return True, ""
    return False, (f"Pointer control needs “{permissions.host_name()}” switched on in Accessibility.")
