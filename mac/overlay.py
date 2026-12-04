"""
mac/overlay.py — the "gestures are on" sign you can see on screen (the Mac counterpart of gesture_badge.py).

A small rounded panel, bottom-right, above every window, click-through, on every Space — drawn with
AppKit directly, so it needs no Tk (which fights menu-bar apps for the main thread on a Mac). It says:
  a dot (amber starting · green ready · red problem) and "Gestures on"; the gesture it sees, the action
  it is heading for and how long to keep holding; what just ran.

`badge_lines()` is pure (no AppKit), so what the badge says is tested on any computer.
`Overlay.update()` must run on the main thread — the menu-bar app calls it from a timer.
"""

from __future__ import annotations

import time

from . import native

W, H1, H2 = 280, 44, 68
MARGIN = 18
FIRED_FOR = 2.6

# G.I.L.'s palette (the same as the chat and the setup page), as 0-255 RGB
COLORS = {
    "surf": (28, 30, 38), "border": (40, 43, 54), "txt": (233, 234, 242), "dim": (155, 160, 180),
    "muted": (120, 125, 145), "accent": (88, 196, 221), "purple": (167, 139, 250),
    "ok": (74, 222, 128), "warn": (251, 191, 36), "fail": (248, 113, 113),
}


def badge_lines(s: dict, now: float | None = None) -> tuple[str, str, str, float]:
    """(dot colour name, headline, small line, progress 0..1) for a gesture_service snapshot."""
    now = time.time() if now is None else now
    last = s.get("last") or {}
    if not s.get("on", True) and s.get("phase") == "off":
        return "muted", "Gestures off", "", 0.0
    if s.get("phase") == "error":
        return "fail", "Gestures need attention", _short(s.get("message")), 0.0
    if s.get("phase") != "ready":
        return "warn", "Starting gestures…", _short(s.get("message")) or "Opening the camera", 0.0
    if s.get("learning"):
        return "purple", "Setup — actions paused", "Nothing runs while you set up", 0.0
    if s.get("asking"):
        return "accent", "Turn on gestures?", "Say yes, always, or not now", 0.0
    if last.get("text") and now - float(last.get("ts") or 0) < FIRED_FOR:
        who = last.get("name") or ""
        return "ok", last["text"], (f"{who} · done" if who else "done"), 1.0
    if s.get("mode") == "cursor":
        return "purple", "Cursor mode", ("Pointing — moving" if s.get("moving") else "Point to move · fist to leave"), 0.0
    st, name, act = s.get("state"), s.get("target_name"), s.get("action_text")
    if st == "scanning" and name:
        return "accent", name, (f"Scanning… → {act}" if act else "Scanning…"), float(s.get("progress") or 0)
    if st == "settling":
        return "accent", "Hand detected", "Hold a gesture steady", 0.0
    if st == "paused":
        return "dim", name or "Done", "Hold on a moment…", 0.0
    if st == "done":
        return "ok", name or "Done", "Done — change gesture to go again", 1.0
    if st == "unsure":
        return "accent", "Scanning…", "Hold one gesture steady", 0.0
    return "ok", "Gestures on", "ready", 0.0


def _short(text, n: int = 64) -> str:
    text = str(text or "").replace("\n", " ").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


class Overlay:
    """The panel. Everything that touches AppKit is in here and is guarded: if the panel can't be
    made, the menu-bar icon still says whether gestures are on."""

    def __init__(self, service):
        self._svc = service
        self._panel = None
        self._parts = {}
        self._h = H1
        self._calm_at = 0.0
        self._visible = False
        self._broken = False
        self._key = None

    # ── building ──────────────────────────────────────────────────────────────
    def _ak(self):
        return native.get("AppKit")

    @staticmethod
    def _const(ak, name: str, fallback: int) -> int:
        return int(getattr(ak, name, fallback))

    def _rgb(self, name: str, alpha: float = 1.0):
        r, g, b = COLORS[name]
        return self._ak().NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, alpha)

    def _build(self) -> bool:
        ak = self._ak()
        if ak is None:
            return False
        c = self._const
        style = c(ak, "NSWindowStyleMaskBorderless", 0) | c(ak, "NSWindowStyleMaskNonactivatingPanel", 128)
        panel = ak.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (W, H1)), style, c(ak, "NSBackingStoreBuffered", 2), False)
        panel.setLevel_(c(ak, "NSStatusWindowLevel", 25))
        panel.setOpaque_(False)
        panel.setBackgroundColor_(ak.NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setIgnoresMouseEvents_(True)              # never gets in the way of what's underneath
        panel.setHidesOnDeactivate_(False)
        panel.setCollectionBehavior_(c(ak, "NSWindowCollectionBehaviorCanJoinAllSpaces", 1)
                                     | c(ak, "NSWindowCollectionBehaviorStationary", 16)
                                     | c(ak, "NSWindowCollectionBehaviorIgnoresCycle", 64)
                                     | c(ak, "NSWindowCollectionBehaviorFullScreenAuxiliary", 256))
        view = panel.contentView()
        view.setWantsLayer_(True)
        layer = view.layer()
        layer.setCornerRadius_(12)
        layer.setBackgroundColor_(self._rgb("surf", 0.97).CGColor())
        layer.setBorderWidth_(1)
        layer.setBorderColor_(self._rgb("border").CGColor())

        def label(bold: bool, size: float):
            f = ak.NSTextField.labelWithString_("")
            f.setFont_(ak.NSFont.boldSystemFontOfSize_(size) if bold else ak.NSFont.systemFontOfSize_(size))
            f.setLineBreakMode_(c(ak, "NSLineBreakByTruncatingTail", 4))
            view.addSubview_(f)
            return f

        def block(radius: float):
            v = ak.NSView.alloc().initWithFrame_(((0, 0), (10, 10)))
            v.setWantsLayer_(True)
            v.layer().setCornerRadius_(radius)
            view.addSubview_(v)
            return v

        self._parts = {"head": label(True, 13), "sub": label(False, 11), "dot": block(5),
                       "bar_bg": block(1), "bar": block(1)}
        self._parts["bar_bg"].layer().setBackgroundColor_(self._rgb("border").CGColor())
        self._panel = panel
        self._layout(H1)
        return True

    def _layout(self, h: int) -> None:
        p, ak = self._parts, self._ak()
        two = h == H2
        p["dot"].setFrame_(((14, h - (21 if two else 22) - 5), (10, 10)))
        if two:
            p["head"].setFrame_(((32, h - 30), (W - 44, 18)))
            p["sub"].setFrame_(((32, h - 50), (W - 44, 16)))
        else:
            p["head"].setFrame_(((32, h / 2 - 9), (W - 150, 18)))
            p["sub"].setFrame_(((W - 114, h / 2 - 8), (102, 16)))
            p["sub"].setAlignment_(2)                   # right
        if two:
            p["sub"].setAlignment_(0)
        p["bar_bg"].setFrame_(((14, 8), (W - 28, 2)))
        self._place(h)

    def _place(self, h: int) -> None:
        ak = self._ak()
        try:
            vf = ak.NSScreen.mainScreen().visibleFrame()
            x = vf.origin.x + vf.size.width - W - MARGIN
            y = vf.origin.y + MARGIN
        except Exception:
            x, y = 40, 40
        self._panel.setFrame_display_(((x, y), (W, h)), True)

    # ── per tick ──────────────────────────────────────────────────────────────
    def update(self, snap: dict | None = None, now: float | None = None) -> None:
        """Refresh the panel from the service. Call on the main thread, a few times a second."""
        if self._broken:
            return
        now = time.time() if now is None else now
        try:
            snap = snap if snap is not None else self._svc.snapshot()
            if not snap.get("on"):
                self.hide()
                return
            if self._panel is None and not self._build():
                self._broken = True
                return
            dot, head, sub, prog = badge_lines(snap, now)
            busy = head != "Gestures on" and snap.get("phase") == "ready"
            if busy:
                self._calm_at = now
            want = H2 if busy or (self._h == H2 and now - self._calm_at < 1.2) or snap.get("phase") != "ready" and sub else H1
            if want != self._h:
                self._h = want
                self._layout(want)
            key = (dot, head, sub, int(prog * 24), self._h)
            if key != self._key:
                self._key = key
                p = self._parts
                p["head"].setStringValue_(head)
                p["head"].setTextColor_(self._rgb("txt"))
                p["sub"].setStringValue_(sub)
                p["sub"].setTextColor_(self._rgb("dim" if dot == "accent" else "muted"))
                p["dot"].layer().setBackgroundColor_(self._rgb(dot).CGColor())
                width = max(3, (W - 28) * prog) if prog > 0 else 0
                p["bar"].setFrame_(((14, 8), (width, 2)))
                p["bar"].layer().setBackgroundColor_(self._rgb("ok" if prog >= 1 else "accent").CGColor())
            if not self._visible:
                self._panel.orderFrontRegardless()
                self._visible = True
        except Exception:
            self._broken = True                           # one failure and we stop: the menu-bar icon still tells the truth

    def hide(self) -> None:
        if self._panel is not None and self._visible:
            try:
                self._panel.orderOut_(None)
            except Exception:
                pass
        self._visible = False
