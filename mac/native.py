"""
mac/native.py — the macOS frameworks, loaded only when asked for.

`get("Quartz")` returns the module, or None when it isn't there (not a Mac, or the pyobjc
piece isn't installed). Tests put fakes in with `override()`; nothing else needs to change.
"""

from __future__ import annotations

import importlib

_cache: dict = {}
_MISSING = object()


def _bare_avfoundation():
    """AVFoundation (the camera and microphone permission) without pyobjc's wrapper package.

    The wrapper imports a CoreMedia piece that needs a Swift library some Intel Macs do not have (seen on a real
    Intel Mac running macOS 15: "Library not loaded: libswiftCoreMedia.dylib"). The permission questions only need the
    one class, so it is taken straight from the system framework; pyobjc-core is told the shape of the one callback.
    """
    import types
    import objc
    objc.loadBundle("AVFoundation", {}, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
    device = objc.lookUpClass("AVCaptureDevice")
    objc.registerMetaDataForSelector(
        b"AVCaptureDevice", b"requestAccessForMediaType:completionHandler:",
        {"arguments": {3: {"callable": {"retval": {"type": b"v"},
                                        "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}}}}})
    return types.SimpleNamespace(AVCaptureDevice=device, AVMediaTypeVideo="vide", AVMediaTypeAudio="soun")


def get(name: str):
    """The module called `name` (Quartz, AppKit, AVFoundation, Foundation, ApplicationServices, rumps), or None."""
    if name in _cache:
        found = _cache[name]
        return None if found is _MISSING else found
    try:
        mod = importlib.import_module(name)
    except Exception:           # ImportError, or a framework that fails to load
        mod = _MISSING
        if name == "AVFoundation":
            try:
                mod = _bare_avfoundation()
            except Exception:
                mod = _MISSING
    _cache[name] = mod
    return None if mod is _MISSING else mod


def override(name: str, module) -> None:
    """For tests: pretend `name` is `module` (None = not installed)."""
    _cache[name] = _MISSING if module is None else module


def reset() -> None:
    _cache.clear()
