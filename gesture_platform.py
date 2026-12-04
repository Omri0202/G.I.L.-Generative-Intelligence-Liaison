"""
gesture_platform.py — Project G.I.L.

The one place the shared gesture code asks "am I on a Mac?".

On Windows `backend()` is None and every caller runs the original Windows code, unchanged.
On a Mac it is the `mac.backend.MacBackend`, which knows how to move the pointer, change the
volume, open a browser profile and so on. Tests can swap one in with `set_backend()`.
"""

from __future__ import annotations

import gilplat

_override = None
_forced = False
_cached = None


def backend():
    """The platform backend, or None on Windows."""
    global _cached
    if _forced:
        return _override
    if not gilplat.IS_MAC:
        return None
    if _cached is None:
        from mac.backend import MacBackend
        _cached = MacBackend()
    return _cached


def set_backend(obj) -> None:
    """For tests: use `obj` as the backend (None = behave like Windows)."""
    global _override, _forced
    _override, _forced = obj, True


def reset() -> None:
    global _override, _forced, _cached
    _override, _forced, _cached = None, False, None
