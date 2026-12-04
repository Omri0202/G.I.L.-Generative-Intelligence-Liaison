"""
mac/system.py — the things a gesture can do to a Mac.

Every action returns (ok, message) — the message is what the on-screen indicator and the
setup page show, in plain words, including the honest "this didn't work because…" ones.

  volume / mute      AppleScript (`osascript`); needs no permission
  play/next/prev     the keyboard's media keys, posted through Quartz; needs Accessibility
  lock the screen    Ctrl+Cmd+Q (needs Accessibility), else `pmset displaysleepnow`
  show desktop       hides every open app, and brings them back the next time
  screenshot         `screencapture` (needs Screen Recording), else the Mac's own Cmd+Shift+3

Nothing here uses a shell; every command is an argument list (mac/proc.py).
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path

from . import native, permissions, proc

# media-key codes (IOKit ev_keymap.h)
NX_KEYTYPE_PLAY, NX_KEYTYPE_NEXT, NX_KEYTYPE_PREVIOUS = 16, 17, 18
_MEDIA_KEYS = {"play_pause": NX_KEYTYPE_PLAY, "next_track": NX_KEYTYPE_NEXT, "prev_track": NX_KEYTYPE_PREVIOUS}
_MEDIA_NAMES = {"play_pause": "Play / pause", "next_track": "Next track", "prev_track": "Previous track"}

# ANSI virtual key codes
KEY_Q, KEY_3 = 12, 20
# CGEventFlags
FLAG_CMD, FLAG_SHIFT, FLAG_CTRL = 0x100000, 0x20000, 0x40000

NEEDS_ACCESSIBILITY = ("Allow “{host}” in Accessibility first — then this works. "
                       "Open the setup page and press “Ask for access”.")


def _need_accessibility() -> tuple[bool, str]:
    return False, NEEDS_ACCESSIBILITY.format(host=permissions.host_name())


# ── volume ────────────────────────────────────────────────────────────────────

_VOL = re.compile(r"output volume:([^,]+).*?output muted:(\w+)", re.S)


def get_volume() -> tuple[int | None, bool | None]:
    """(volume 0-100, muted). None for a part this output can't report (HDMI/DisplayPort speakers)."""
    rc, out, _ = proc.osascript("get volume settings", 5)
    if rc != 0:
        return None, None
    m = _VOL.search(out)
    if not m:
        return None, None
    raw = m.group(1).strip()
    vol = int(raw) if raw.lstrip("-").isdigit() else None
    return vol, {"true": True, "false": False}.get(m.group(2).lower())


def set_volume(level: int) -> tuple[bool, str]:
    level = max(0, min(100, int(level)))
    rc, _, err = proc.osascript(f"set volume output volume {level}", 5)
    if rc != 0:
        return False, "This Mac couldn't change the volume." + (f" ({err.strip()[:80]})" if err.strip() else "")
    return True, f"Volume {level}%"


def change_volume(delta: int) -> tuple[bool, str]:
    vol, _ = get_volume()
    if vol is None:
        return False, ("The volume can't be changed from here for this speaker or screen. "
                       "Use its own volume buttons.")
    return set_volume(vol + delta)


def toggle_mute() -> tuple[bool, str]:
    _, muted = get_volume()
    want = not bool(muted)
    rc, _, _ = proc.osascript("set volume " + ("with" if want else "without") + " output muted", 5)
    if rc != 0:
        return False, "This Mac couldn't mute."
    return True, "Muted" if want else "Unmuted"


# ── keys ──────────────────────────────────────────────────────────────────────

def _quartz():
    return native.get("Quartz")


def post_key(keycode: int, flags: int = 0) -> bool:
    """Press and release one key (with modifier flags) as if typed. Needs Accessibility."""
    q = _quartz()
    if q is None:
        return False
    try:
        for down in (True, False):
            ev = q.CGEventCreateKeyboardEvent(None, keycode, down)
            q.CGEventSetFlags(ev, flags if down else 0)
            q.CGEventPost(q.kCGHIDEventTap, ev)
        return True
    except Exception:
        return False


def post_media_key(key: int) -> bool:
    """Press and release a media key (play, next, previous…). Needs Accessibility."""
    appkit, q = native.get("AppKit"), _quartz()
    if appkit is None or q is None:
        return False
    try:
        for down in (True, False):
            flags = (0xA if down else 0xB) << 8
            ev = appkit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                appkit.NSSystemDefined, (0, 0), flags, 0, 0, 0, 8, (key << 16) | flags, -1)
            q.CGEventPost(q.kCGHIDEventTap, ev.CGEvent())
        return True
    except Exception:
        return False


def media(action: str) -> tuple[bool, str]:
    key = _MEDIA_KEYS.get(action)
    if key is None:
        return False, "Not a media action."
    if permissions.accessibility_status() != permissions.GRANTED:
        return _need_accessibility()
    if not post_media_key(key):
        return False, "I couldn't press the media key."
    return True, _MEDIA_NAMES[action]


# ── screen ────────────────────────────────────────────────────────────────────

def lock_screen() -> tuple[bool, str]:
    if permissions.accessibility_status() == permissions.GRANTED and post_key(KEY_Q, FLAG_CTRL | FLAG_CMD):
        return True, "Screen locked"
    rc, _, _ = proc.run([proc.PMSET, "displaysleepnow"], 5)       # locks too when "require password" is immediate
    if rc == 0:
        return True, "Screen off — it locks if your Mac asks for a password straight away"
    return False, "I couldn't lock the screen."


_hidden_pids: list[int] = []
_hidden_lock = threading.Lock()


def show_desktop() -> tuple[bool, str]:
    """Hide every open app; do it again to bring them back."""
    appkit = native.get("AppKit")
    if appkit is None:
        return False, "This needs the Mac's window system, which isn't available."
    try:
        apps = list(appkit.NSWorkspace.sharedWorkspace().runningApplications())
    except Exception:
        return False, "I couldn't see which apps are open."
    with _hidden_lock:
        if _hidden_pids:
            back = 0
            for app in apps:
                if app.processIdentifier() in _hidden_pids:
                    try:
                        app.unhide()
                        back += 1
                    except Exception:
                        pass
            _hidden_pids.clear()
            return True, "Apps are back"
        me = os.getpid()
        for app in apps:
            try:
                if (app.activationPolicy() == 0 and not app.isHidden()
                        and app.processIdentifier() != me
                        and str(app.bundleIdentifier() or "") != "com.apple.finder"):
                    if app.hide():
                        _hidden_pids.append(app.processIdentifier())
            except Exception:
                continue
        return True, "Desktop shown — do it again to bring the apps back"


def pictures_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Pictures"


def screenshot(folder: Path | None = None, now: datetime | None = None) -> tuple[bool, str]:
    """Save a picture of the screen. Without Screen Recording the Mac's own shortcut is used instead."""
    folder = folder or pictures_dir()
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    path = folder / f"GIL_{stamp}.png"
    if permissions.screen_recording_status() != permissions.DENIED:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        rc, _, err = proc.run([proc.SCREENCAPTURE, "-x", str(path)], 15)
        try:
            good = rc == 0 and path.is_file() and path.stat().st_size > 0
        except OSError:
            good = False
        if good:
            return True, "Screenshot saved to Pictures"
    # Screen Recording is off: ask macOS to take it itself (Cmd+Shift+3 saves to the Desktop).
    if permissions.accessibility_status() == permissions.GRANTED and post_key(KEY_3, FLAG_CMD | FLAG_SHIFT):
        return True, "Screenshot taken by macOS (saved to your Desktop)"
    return False, ("Screenshots need “Screen Recording” (or Accessibility) switched on for "
                   f"{permissions.host_name()}. Open the setup page.")


# ── sound / notifications ─────────────────────────────────────────────────────

def say(text: str) -> bool:
    """Speak with the Mac's own voice (used by the setup, never by gestures)."""
    return proc.spawn([proc.SAY, text[:500]])


def notify(title: str, text: str) -> bool:
    """A notification-centre banner. AppleScript strings are escaped, never pasted raw."""
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:200] + '"'
    rc, _, _ = proc.osascript(f"display notification {q(text)} with title {q(title)}", 5)
    return rc == 0


# ── dispatch for the gesture catalog ──────────────────────────────────────────

def run_quick(action: str) -> tuple[bool, str] | None:
    """Do a catalog quick action. None means 'not an action this module knows'."""
    if action == "volume_up":
        return change_volume(+10)
    if action == "volume_down":
        return change_volume(-10)
    if action == "mute_toggle":
        return toggle_mute()
    if action in _MEDIA_KEYS:
        return media(action)
    if action == "screenshot":
        return screenshot()
    if action == "show_desktop":
        return show_desktop()
    if action == "lock_screen":
        return lock_screen()
    return None
