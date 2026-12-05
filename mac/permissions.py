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
from pathlib import Path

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

#: the app's identity in macOS's privacy database (the same text as in gil-app.spec) and each kind's name for `tccutil`
BUNDLE_ID = "com.omri.gil"
_TCC_SERVICES = {"camera": "Camera", "microphone": "Microphone", "accessibility": "Accessibility",
                 "screen": "ScreenCapture", "input": "ListenEvent", "automation": "AppleEvents"}

_LIBS = "/System/Library/Frameworks/{0}.framework/{0}"

#: how long the “Ask for access” button waits for the person to answer the camera / microphone box before it answers
ASK_WAIT = 8.0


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


def _coregraphics_says(name: str):
    """True/False from one of CoreGraphics' yes/no functions (CGPreflightScreenCaptureAccess …), straight from the system
    library — so it works even if pyobjc's Quartz wrapper is missing that function. None = this Mac doesn't have it."""
    try:
        fn = getattr(ctypes.cdll.LoadLibrary(_LIBS.format("CoreGraphics")), name)
        fn.restype, fn.argtypes = ctypes.c_bool, []
        return bool(fn())
    except (OSError, AttributeError):
        return None


def _cg(function: str):
    """Quartz's answer from `function` (a name like CGPreflightScreenCaptureAccess), or the system library's, or None."""
    q = native.get("Quartz")
    try:
        if q is not None and hasattr(q, function):
            return bool(getattr(q, function)())
    except Exception:
        pass
    return _coregraphics_says(function)


def screen_recording_status() -> str:
    answer = _cg("CGPreflightScreenCaptureAccess")
    return UNKNOWN if answer is None else (GRANTED if answer else DENIED)      # before macOS 10.15 nothing needs asking


def input_monitoring_status() -> str:
    """GRANTED when this app may hear the keyboard shortcuts (Ctrl+Shift+G …) while another app is in front."""
    answer = _cg("CGPreflightListenEventAccess")
    return UNKNOWN if answer is None else (GRANTED if answer else DENIED)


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


def _ask_accessibility_with_the_system_library() -> str | None:
    """AXIsProcessTrustedWithOptions({prompt: yes}) through ctypes: pyobjc's ApplicationServices wrapper is not part of the app,
    and without this call macOS never LISTS the app under Accessibility (the person is left to find it with “+”)."""
    lib = _ax_lib()
    try:
        if lib is None:
            return None
        cf = ctypes.cdll.LoadLibrary(_LIBS.format("CoreFoundation"))
        prompt_key = ctypes.c_void_p.in_dll(lib, "kAXTrustedCheckOptionPrompt")
        yes = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        keys, values = (ctypes.c_void_p * 1)(prompt_key.value), (ctypes.c_void_p * 1)(yes.value)
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                          ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
        options = cf.CFDictionaryCreate(None, keys, values, 1,
                                        ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                        ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
        lib.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
        lib.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        trusted = lib.AXIsProcessTrustedWithOptions(options)
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease(options)
        return GRANTED if trusted else DENIED
    except (OSError, AttributeError, ValueError):
        return None


def request_accessibility() -> str:
    """Show macOS's 'G.I.L. would like to control this computer' box (it has an 'Open System Settings' button)."""
    if accessibility_status() == GRANTED:
        return GRANTED
    appsvc = native.get("ApplicationServices")
    found = native.get("Foundation")
    try:
        if appsvc is not None and found is not None:
            opts = found.NSDictionary.dictionaryWithObject_forKey_(True, appsvc.kAXTrustedCheckOptionPrompt)
            return GRANTED if appsvc.AXIsProcessTrustedWithOptions(opts) else DENIED
    except Exception:
        pass
    asked = _ask_accessibility_with_the_system_library()
    if asked is not None:
        return asked
    open_settings("accessibility")
    return accessibility_status()


def _ask_coregraphics(function: str, status, kind: str) -> str:
    """CGRequestScreenCaptureAccess / CGRequestListenEventAccess: they make macOS list the app and show its box."""
    if status() == GRANTED:
        return GRANTED
    answer = _cg(function)
    if answer is None:                                  # this Mac has no such question: send the person to the page instead
        open_settings(kind)
        return status()
    return GRANTED if answer else DENIED


def request_screen_recording() -> str:
    return _ask_coregraphics("CGRequestScreenCaptureAccess", screen_recording_status, "screen")


def request_input_monitoring() -> str:
    return _ask_coregraphics("CGRequestListenEventAccess", input_monitoring_status, "input")


def button_verbs(kind: str, state: str) -> list[tuple[str, str]]:
    """(what, label) for the buttons under one permission, in the order to try them. The pages add their own prefix to `what`
    (request, settings, finder, reset)."""
    if state == GRANTED:
        return []
    out = []
    if state == NOT_ASKED or (state in (DENIED, UNKNOWN) and kind in ("accessibility", "screen", "input")):
        out.append(("request", "Ask for access"))
    out.append(("settings", "Open the Settings page"))
    if paths.bundle_path() is not None:                 # (run from source, the app listed is Terminal: nothing of ours to show)
        if kind != "automation":                        # (Automation lists itself when the app asks)
            out.append(("finder", f"Show {host_name()} in Finder"))
        if state in (DENIED, UNKNOWN):
            out.append(("reset", "Start over for this one"))
    return out


def request(kind: str) -> str:
    return {"camera": lambda: request_camera(ASK_WAIT), "microphone": lambda: request_microphone(ASK_WAIT),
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


def reveal_app() -> bool:
    """Show the app in Finder, selected: the thing to drag into a Privacy list that doesn't show it (or to pick after “+”)."""
    bundle = paths.bundle_path() or Path("/Applications/GIL.app")
    rc, _, _ = proc.run([proc.OPEN, "-R", str(bundle)], 8)
    return rc == 0


def reset(kind: str) -> tuple[bool, str]:
    """Make macOS forget what it knows about this app for one kind of permission, so it asks afresh (the box comes back and the
    app is listed again). The cure when a switch is ON in Settings but the app still can't use it — which happens after an update."""
    service = _TCC_SERVICES.get(kind)
    if not service or paths.bundle_path() is None:
        return False, "That only works for the installed G.I.L. app."
    rc, _, err = proc.run(["/usr/bin/tccutil", "reset", service, BUNDLE_ID], 10)
    if rc != 0:
        return False, "macOS wouldn't reset it" + (f" ({err.strip()[:80]})." if err.strip() else ".")
    return True, f"Started over for {_TITLES.get(kind, kind)}. Press “Ask for access” again."


def after_request_text(kind: str, state: str) -> str:
    """What to tell the person right after “Ask for access”: the box is on screen now, so say so (not “press Ask for access”)."""
    host = host_name()
    if state == GRANTED:
        return "Allowed."
    if state == NOT_ASKED:
        return "macOS is asking now — press OK (or Allow) in the box. If you don't see it, look behind your other windows."
    if state in (DENIED, UNKNOWN) and kind in ("accessibility", "screen", "input"):
        return (f"A box from macOS should be on screen now. Press “Open System Settings” in it and switch “{host}” ON. "
                f"If no box appeared, the “Show {host} in Finder” button below helps: drag it into the list in {where_in_settings(kind)}.")
    return fix_text(kind, state)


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
                f"If {host} isn't in the list: press “Show {host} in Finder”, then drag it into the list "
                f"(or press the “+” button under the list, choose {host} in Applications, and switch it on).{extra} "
                f"If it IS in the list and ON but still doesn't work, press “Start over for this one”, then “Ask for access”. "
                f"Then come back and press Check again.")
    return f"I couldn't tell. Open {where} and make sure “{host}” is switched ON."
