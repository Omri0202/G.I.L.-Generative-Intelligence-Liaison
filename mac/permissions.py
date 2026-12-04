"""
mac/permissions.py — the things macOS makes the user switch on by hand.

macOS asks permission per APP, and which app it blames depends on how G.I.L. was started:
the G.I.L. app itself when opened normally, Terminal (or whichever program) when run from a
command line. `host_name()` says which, so the instructions name the right one.

  Camera         see the hand                         (asks by itself the first time)
  Accessibility  move the pointer, press media keys   (the user must switch it on in Settings)
  Screen Rec.    take screenshots of other apps       (optional: there is a fallback)
  Microphone     voice commands                       (full G.I.L.)
  Input Monitoring  the keyboard shortcuts (Ctrl+Shift+G…)  (optional)
  Automation     move windows, read what Spotify plays (optional; macOS asks per app)

Every function returns plain data; the Settings pane and the prompt are opened by `open_settings`/`request_*`.
"""

from __future__ import annotations

import ctypes
import threading
import time

from . import native, paths, proc, sysinfo

GRANTED, DENIED, NOT_ASKED, RESTRICTED, UNKNOWN = "granted", "denied", "not_asked", "restricted", "unknown"

_AV_STATUS = {0: NOT_ASKED, 1: RESTRICTED, 2: DENIED, 3: GRANTED}

#: kind → the Settings pane's anchor
_PANES = {
    "camera": "Privacy_Camera",
    "microphone": "Privacy_Microphone",
    "accessibility": "Privacy_Accessibility",
    "screen": "Privacy_ScreenCapture",
    "input": "Privacy_ListenEvent",
    "automation": "Privacy_Automation",
}
_TITLES = {"camera": "Camera", "microphone": "Microphone", "accessibility": "Accessibility",
           "screen": "Screen Recording", "input": "Input Monitoring", "automation": "Automation"}


def host_name() -> str:
    """The app macOS will list in Privacy settings: this app, or the Terminal it was started from."""
    import os
    b = paths.bundle_path()
    if b is not None:
        return b.stem
    term = os.environ.get("TERM_PROGRAM", "")
    return {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code"}.get(
        term, term or "Terminal")


# ── asking macOS ──────────────────────────────────────────────────────────────

def _av_status(media: str) -> str:
    av = native.get("AVFoundation")
    if av is None:
        return UNKNOWN
    try:
        kind = av.AVMediaTypeVideo if media == "video" else av.AVMediaTypeAudio
        return _AV_STATUS.get(int(av.AVCaptureDevice.authorizationStatusForMediaType_(kind)), UNKNOWN)
    except Exception:
        return UNKNOWN


def camera_status() -> str:
    return _av_status("video")


def microphone_status() -> str:
    return _av_status("audio")


def _ax_lib():
    try:
        lib = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return lib
    except (OSError, AttributeError):
        return None


def accessibility_status() -> str:
    """GRANTED when this app may post key/mouse events and press media keys."""
    appsvc = native.get("ApplicationServices")
    try:
        if appsvc is not None and hasattr(appsvc, "AXIsProcessTrusted"):
            return GRANTED if appsvc.AXIsProcessTrusted() else DENIED
    except Exception:
        pass
    lib = _ax_lib()
    if lib is None:
        return UNKNOWN
    try:
        return GRANTED if lib.AXIsProcessTrusted() else DENIED
    except Exception:
        return UNKNOWN


def screen_recording_status() -> str:
    q = native.get("Quartz")
    if q is None or not hasattr(q, "CGPreflightScreenCaptureAccess"):
        return UNKNOWN                         # before macOS 10.15 nothing needs asking
    try:
        return GRANTED if q.CGPreflightScreenCaptureAccess() else DENIED
    except Exception:
        return UNKNOWN


def input_monitoring_status() -> str:
    """GRANTED when this app may hear the keyboard shortcuts (Ctrl+Shift+G …) while another app is in front."""
    q = native.get("Quartz")
    if q is None or not hasattr(q, "CGPreflightListenEventAccess"):
        return UNKNOWN
    try:
        return GRANTED if q.CGPreflightListenEventAccess() else DENIED
    except Exception:
        return UNKNOWN


#: the answer the last time the person pressed "Ask for access" — asking is the only way to find out, so it is remembered
_automation = {"state": NOT_ASKED}


def automation_status(target: str = "System Events") -> str:
    """Whether this app may control `target`. Asking is the only way to find out, and macOS shows its own
    'wants to control …' box the first time — so this is only called when the person pressed the button."""
    rc, _, err = proc.osascript(f'tell application "{target}" to get name', 12)
    if rc == 0:
        state = GRANTED
    elif "-1743" in err or "not allowed" in err.lower():
        state = DENIED
    else:
        state = UNKNOWN
    _automation["state"] = state
    return state


def status(kind: str) -> str:
    return {"camera": camera_status, "microphone": microphone_status,
            "accessibility": accessibility_status, "screen": screen_recording_status,
            "input": input_monitoring_status, "automation": lambda: _automation["state"]}.get(kind, lambda: UNKNOWN)()


# ── making macOS ask ──────────────────────────────────────────────────────────

def request_camera(wait: float = 0.0) -> str:
    """Make macOS show its 'G.I.L. would like to access the camera' box. Returns the status
    (after waiting up to `wait` seconds for the answer)."""
    return _request_av("video", wait)


def request_microphone(wait: float = 0.0) -> str:
    return _request_av("audio", wait)


def _request_av(media: str, wait: float) -> str:
    av = native.get("AVFoundation")
    now = _av_status(media)
    if av is None or now != NOT_ASKED:
        return now                                  # already answered, or can't ask
    try:
        kind = av.AVMediaTypeVideo if media == "video" else av.AVMediaTypeAudio
        av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(kind, lambda granted: None)
    except Exception:
        return _av_status(media)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(0.25)
        now = _av_status(media)
        if now != NOT_ASKED:
            return now
    return _av_status(media)


def request_accessibility() -> str:
    """Show macOS's 'G.I.L. would like to control this computer' box (it has an 'Open System Settings' button)."""
    appsvc = native.get("ApplicationServices")
    found = native.get("Foundation")
    try:
        if appsvc is not None and found is not None:
            opts = found.NSDictionary.dictionaryWithObject_forKey_(True, appsvc.kAXTrustedCheckOptionPrompt)
            return GRANTED if appsvc.AXIsProcessTrustedWithOptions(opts) else DENIED
    except Exception:
        pass
    open_settings("accessibility")
    return accessibility_status()


def request_screen_recording() -> str:
    q = native.get("Quartz")
    try:
        if q is not None and hasattr(q, "CGRequestScreenCaptureAccess"):
            return GRANTED if q.CGRequestScreenCaptureAccess() else DENIED
    except Exception:
        pass
    open_settings("screen")
    return screen_recording_status()


def request_input_monitoring() -> str:
    q = native.get("Quartz")
    try:
        if q is not None and hasattr(q, "CGRequestListenEventAccess"):
            return GRANTED if q.CGRequestListenEventAccess() else DENIED
    except Exception:
        pass
    open_settings("input")
    return input_monitoring_status()


def request(kind: str) -> str:
    return {"camera": request_camera, "microphone": request_microphone,
            "accessibility": request_accessibility, "screen": request_screen_recording,
            "input": request_input_monitoring, "automation": automation_status}.get(
        kind, lambda: UNKNOWN)()


def open_settings(kind: str) -> bool:
    """Open System Settings on the right page."""
    pane = _PANES.get(kind)
    if not pane:
        return False
    rc, _, _ = proc.run([proc.OPEN, f"x-apple.systempreferences:com.apple.preference.security?{pane}"], 8)
    return rc == 0


# ── telling the user what to do ───────────────────────────────────────────────

def where_in_settings(kind: str, version: str | None = None) -> str:
    """'System Settings → Privacy & Security → Camera' (or the older wording)."""
    title = _TITLES.get(kind, kind.title())
    if sysinfo.uses_system_settings(version):
        return f"System Settings → Privacy & Security → {title}"
    return f"System Preferences → Security & Privacy → Privacy → {title}"


def fix_text(kind: str, state: str, version: str | None = None) -> str:
    """Exactly what to click, in plain words. '' when nothing is needed."""
    host = host_name()
    where = where_in_settings(kind, version)
    what = {"camera": "see your hand", "microphone": "hear you",
            "accessibility": "move the pointer and press media keys",
            "screen": "take screenshots of your windows",
            "input": "hear the keyboard shortcuts", "automation": "move windows and read what is playing"}.get(kind, "work")
    if state == GRANTED:
        return ""
    if state == NOT_ASKED:
        return (f"Click “Ask for access”. macOS will show a box — press OK (or Allow) so {host} can {what}.")
    if state == RESTRICTED:
        return (f"This Mac has {_TITLES.get(kind, kind)} switched off by a restriction (a work or school "
                f"profile, or Screen Time). It has to be allowed there first.")
    if state == DENIED:
        extra = ""
        if kind == "accessibility":
            extra = " If it's already in the list, switch it off and on again."
        return (f"Open {where}, find “{host}” in the list and switch it ON. "
                f"If {host} isn't in the list, press the “+” button, choose it, and switch it on.{extra} "
                f"Then come back and press Check again.")
    return f"I couldn't tell. Open {where} and make sure “{host}” is switched ON."
