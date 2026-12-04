"""
mac/native.py — the macOS frameworks, loaded only when asked for.

`get("Quartz")` returns the module, or None when it isn't there (not a Mac, or the pyobjc
piece isn't installed). Tests put fakes in with `override()`; nothing else needs to change.
"""

from __future__ import annotations

import importlib

_cache: dict = {}
_MISSING = object()


def get(name: str):
    """The module called `name` (Quartz, AppKit, AVFoundation, Foundation, ApplicationServices, rumps), or None."""
    if name in _cache:
        found = _cache[name]
        return None if found is _MISSING else found
    try:
        mod = importlib.import_module(name)
    except Exception:           # ImportError, or a framework that fails to load
        mod = _MISSING
    _cache[name] = mod
    return None if mod is _MISSING else mod


def override(name: str, module) -> None:
    """For tests: pretend `name` is `module` (None = not installed)."""
    _cache[name] = _MISSING if module is None else module


def reset() -> None:
    _cache.clear()
