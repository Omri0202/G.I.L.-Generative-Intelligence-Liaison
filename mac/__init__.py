"""
G.I.L. for Mac.

Everything Mac-specific lives in this package; the shared G.I.L. modules only reach it
through `gesture_platform` (and, later, `gilplat`). Importing any module here is safe on
any OS — the macOS frameworks (Quartz, AppKit, AVFoundation, rumps) are loaded lazily, only
when a function that needs them runs. That is what lets the whole package be tested on a
Windows PC with the system calls faked.
"""

VERSION = "0.1.1"
