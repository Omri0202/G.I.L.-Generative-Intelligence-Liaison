"""
mac/hotkeys.py — G.I.L.'s keyboard shortcuts on a Mac (Windows uses the `keyboard` library, which a Mac won't
allow without full administrator rights).

  Ctrl+Shift+G   wake G.I.L.          Ctrl+Shift+C   open the chat          Ctrl+Shift+S   look at the screen

macOS lets an app hear keys typed in OTHER apps only after the person switches "Input Monitoring" on, so
this is an optional extra: without it nothing breaks, and the setup page says what to switch on.
The shortcuts are listened for, never swallowed — the app in front still gets the keys.
"""

from __future__ import annotations

from . import native

NS_KEY_DOWN_MASK = 1 << 10
MOD_MASK = 0xFFFF0000                          # NSEventModifierFlagDeviceIndependentFlagsMask
MOD_FLAGS = {"ctrl": 1 << 18, "control": 1 << 18, "shift": 1 << 17, "alt": 1 << 19, "option": 1 << 19,
             "cmd": 1 << 20, "command": 1 << 20}
KEYCODES = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
            "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
            "k": 40, "n": 45, "m": 46, "space": 49}

DEFAULTS = (("ctrl+shift+g", "wake"), ("ctrl+shift+c", "chat"), ("ctrl+shift+s", "screen"))


def parse(combo: str) -> tuple[int, int]:
    """'ctrl+shift+g' → (key code, modifier flags). Raises ValueError for anything it doesn't know."""
    flags, code = 0, None
    for part in combo.lower().replace(" ", "").split("+"):
        if part in MOD_FLAGS:
            flags |= MOD_FLAGS[part]
        elif part in KEYCODES:
            code = KEYCODES[part]
        else:
            raise ValueError(f"unknown key {part!r}")
    if code is None or not flags:
        raise ValueError("a shortcut needs a letter and at least one modifier key")
    return code, flags


class Hotkeys:
    def __init__(self):
        self._bindings: dict[tuple[int, int], object] = {}
        self._monitor = None

    def add(self, combo: str, fn) -> None:
        self._bindings[parse(combo)] = fn

    def handle(self, key_code: int, modifier_flags: int) -> bool:
        fn = self._bindings.get((int(key_code), int(modifier_flags) & MOD_MASK))
        if fn is None:
            return False
        try:
            fn()
        except Exception:
            pass
        return True

    def start(self) -> bool:
        """Begin listening. False when the Mac's AppKit isn't there, or macOS refused (no Input Monitoring)."""
        appkit = native.get("AppKit")
        if appkit is None or self._monitor is not None:
            return self._monitor is not None
        try:
            self._monitor = appkit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NS_KEY_DOWN_MASK, lambda ev: self.handle(ev.keyCode(), ev.modifierFlags()))
        except Exception:
            self._monitor = None
        return self._monitor is not None

    def stop(self) -> None:
        appkit = native.get("AppKit")
        if self._monitor is not None and appkit is not None:
            try:
                appkit.NSEvent.removeMonitor_(self._monitor)
            except Exception:
                pass
        self._monitor = None


_instance: Hotkeys | None = None


def register_defaults(engine) -> bool:
    """Wire the three shortcuts to a ConversationEngine. Safe to call more than once."""
    global _instance
    if _instance is not None:
        return True
    hk = Hotkeys()
    hk.add("ctrl+shift+g", engine._manual_activate)
    hk.add("ctrl+shift+c", lambda: engine.window.after(0, engine.window._open_chat_window))
    hk.add("ctrl+shift+s", engine._visual_inspect)
    ok = hk.start()
    _instance = hk if ok else None
    return ok
