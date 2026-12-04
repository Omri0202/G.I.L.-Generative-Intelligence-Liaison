"""
mac/desktop.py — what G.I.L. does to a Mac's desktop (the Mac side of actions.py, pc_control.py,
context_engine.py, screen.py, notes.py and notify.py).

Rules, the same as the rest of mac/:
  * every command is an argument list with a full path and a timeout (mac/proc.py) — never a shell string;
  * anything typed into AppleScript is escaped by `applescript_quote`, never pasted raw;
  * a part that needs a permission says so in plain words instead of failing silently;
  * nothing here pops a permission question by surprise — reading a window title, for instance, uses
    the Screen Recording permission only if the person already gave it.
"""

from __future__ import annotations

import os
import re
import shlex
import threading
from pathlib import Path

from . import native, permissions, proc, system

PBPASTE = "/usr/bin/pbpaste"
PBCOPY = proc.PBCOPY
AFPLAY = "/usr/bin/afplay"
PGREP = "/usr/bin/pgrep"
TINK = "/System/Library/Sounds/Tink.aiff"

#: where Mac apps live (the second number is how many folders deep to look)
APP_FOLDERS = (("/Applications", 2), ("/System/Applications", 2), ("/System/Library/CoreServices", 1),
               ("~/Applications", 2))


# ── AppleScript text ───────────────────────────────────────────────────────────

def applescript_quote(text: str, limit: int = 4000) -> str:
    """A string literal AppleScript will read as exactly `text` (quotes and backslashes escaped)."""
    s = str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return '"' + s[:limit] + '"'


# ── clipboard ──────────────────────────────────────────────────────────────────

def clipboard_get(limit: int = 100_000) -> str:
    rc, out, _ = proc.run([PBPASTE], 3)
    return out[:limit] if rc == 0 else ""


def clipboard_set(text: str) -> bool:
    return proc.run([PBCOPY], 3, input_text=text)[0] == 0


def clipboard_clear() -> bool:
    return clipboard_set("")


# ── apps ───────────────────────────────────────────────────────────────────────

def app_index(folders=APP_FOLDERS) -> dict[str, str]:
    """{lower-case app name: path to the .app} for the apps installed on this Mac."""
    index: dict[str, str] = {}

    def walk(base: Path, depth: int) -> None:
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            try:
                if e.name.endswith(".app") and e.is_dir():
                    index.setdefault(e.name[:-4].lower(), e.path)
                elif depth > 1 and e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                    walk(Path(e.path), depth - 1)
            except OSError:
                continue

    for folder, depth in folders:
        walk(Path(os.path.expanduser(folder)), depth)
    return index


def open_path(path: str) -> bool:
    return proc.run([proc.OPEN, str(path)], 15)[0] == 0


def open_app_path(path: str) -> bool:
    return proc.run([proc.OPEN, str(path)], 15)[0] == 0


def open_url(url: str) -> bool:
    """A web link in the default browser. Anything that isn't http(s) is refused."""
    url = (url or "").strip()
    if not re.match(r"^https?://[^\s\"<>]+$", url, re.I):
        return False
    return proc.run([proc.OPEN, url], 10)[0] == 0


def running_apps(limit: int = 22) -> list[str]:
    """The apps with a window or a Dock icon that are open right now (not background helpers)."""
    appkit = native.get("AppKit")
    names: list[str] = []
    if appkit is not None:
        try:
            for app in appkit.NSWorkspace.sharedWorkspace().runningApplications():
                if app.activationPolicy() == 0:
                    n = str(app.localizedName() or "").strip()
                    if n and n not in names:
                        names.append(n)
        except Exception:
            names = []
    return sorted(names, key=str.lower)[:limit]


def foreground_app() -> str:
    """The name of the app in front ('Safari'), or ''."""
    appkit = native.get("AppKit")
    if appkit is None:
        return ""
    try:
        app = appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.localizedName() or "") if app is not None else ""
    except Exception:
        return ""


def foreground_pid() -> int:
    appkit = native.get("AppKit")
    if appkit is None:
        return 0
    try:
        app = appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app is not None else 0
    except Exception:
        return 0


def foreground_title() -> str:
    """The title of the front window. Needs Screen Recording; without it only the app name is known."""
    q = native.get("Quartz")
    appkit = native.get("AppKit")
    if q is None or appkit is None:
        return ""
    if permissions.screen_recording_status() != permissions.GRANTED:
        return ""
    try:
        front = appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        pid = int(front.processIdentifier())
        windows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
                                               q.kCGNullWindowID) or []
        for w in windows:                                  # front-to-back order
            if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                title = str(w.get("kCGWindowName") or "").strip()
                if title:
                    return title
    except Exception:
        return ""
    return ""


def focus_app(name: str) -> tuple[bool, str]:
    name = (name or "").strip()
    if not name or name.startswith("-"):
        return False, "Which app?"
    rc, _, _ = proc.run([proc.OPEN, "-a", name], 10)
    return (rc == 0), (f"Focused: {name}" if rc == 0 else f"Window not found: {name}")


def quit_app(name: str) -> tuple[bool, str]:
    """Ask an app to close the way the Mac does (it may ask to save)."""
    name = (name or "").strip()
    if not name or name.startswith("-"):
        return False, "Which app?"
    if name.lower() not in {a.lower() for a in running_apps(200)}:
        return False, f"Process not found: {name}"
    rc, _, _ = proc.osascript(f"tell application {applescript_quote(name)} to quit", 10)
    return (rc == 0), (f"Closed: {name}" if rc == 0 else f"Could not close {name}")


# ── windows (System Events: needs Accessibility, and the "control System Events" question) ─────

NEEDS_AX = ("Moving windows needs Accessibility for {host}: open the setup page and press “Ask for access”.")


def _visible_frame() -> tuple[int, int, int, int]:
    """(x, y, width, height) of the usable screen in points, measured from the top-left corner."""
    appkit = native.get("AppKit")
    try:
        scr = appkit.NSScreen.mainScreen()
        full, vis = scr.frame(), scr.visibleFrame()
        x = int(vis.origin.x - full.origin.x)
        y = int(full.size.height - (vis.origin.y - full.origin.y) - vis.size.height)
        return x, y, int(vis.size.width), int(vis.size.height)
    except Exception:
        w, h = system_screen_size()
        return 0, 25, w, h - 25


def system_screen_size() -> tuple[int, int]:
    from . import pointer
    return pointer.screen_size()


def _set_front_window(app: str, x: int, y: int, w: int, h: int) -> bool:
    script = (f'tell application "System Events" to tell process {applescript_quote(app)} to '
              f"tell window 1 to (set position to {{{x}, {y}}}) & (set size to {{{w}, {h}}})")
    return proc.osascript(script, 10)[0] == 0


def maximize_window(app: str = "") -> tuple[bool, str]:
    if permissions.accessibility_status() != permissions.GRANTED:
        return False, NEEDS_AX.format(host=permissions.host_name())
    app = (app or foreground_app()).strip()
    if not app:
        return False, "I couldn't tell which window to enlarge."
    if app.lower() not in {a.lower() for a in running_apps(200)}:
        return False, f"Window not found: {app}"
    focus_app(app)
    x, y, w, h = _visible_frame()
    ok = _set_front_window(app, x, y, w, h)
    return ok, (f"Maximized: {app}" if ok else f"I couldn't resize {app}'s window.")


def arrange_windows(app1: str, app2: str = "") -> tuple[bool, str]:
    """Put one app on the left half of the screen and another on the right."""
    if permissions.accessibility_status() != permissions.GRANTED:
        return False, NEEDS_AX.format(host=permissions.host_name())
    x, y, w, h = _visible_frame()
    half = w // 2
    done = []
    for app, left in ((app1, True), (app2, False)):
        if not (app or "").strip():
            continue
        focus_app(app)
        if _set_front_window(app.strip(), x if left else x + half, y, half, h):
            done.append(app.strip())
    if not done:
        return False, "I couldn't move those windows."
    return True, f"Arranged windows: {app1} | {app2 or 'other'}"


# ── a terminal window ──────────────────────────────────────────────────────────

def open_terminal(command: str = "", cwd: str | None = None) -> bool:
    """A new Terminal window, optionally in a folder and running a command."""
    parts = []
    if cwd:
        parts.append(f"cd {shlex.quote(str(cwd))}")
    if command:
        parts.append(command)
    line = " && ".join(parts)
    script = ('tell application "Terminal"\nactivate\n'
              + (f"do script {applescript_quote(line)}\n" if line else "do script \"\"\n") + "end tell")
    return proc.run([proc.OSASCRIPT, "-e", script], 15)[0] == 0


# ── keys ───────────────────────────────────────────────────────────────────────

KEYCODES = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
            "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
            "k": 40, "n": 45, "m": 46, "return": 36, "enter": 36, "tab": 48, "space": 49, "esc": 53,
            "left": 123, "right": 124, "down": 125, "up": 126}
MODIFIERS = {"cmd": system.FLAG_CMD, "command": system.FLAG_CMD, "shift": system.FLAG_SHIFT,
             "ctrl": system.FLAG_CTRL, "control": system.FLAG_CTRL, "alt": 0x80000, "option": 0x80000}


def hotkey(*keys: str) -> tuple[bool, str]:
    """Press a shortcut, e.g. hotkey("cmd", "v"). Needs Accessibility."""
    if permissions.accessibility_status() != permissions.GRANTED:
        return False, system.NEEDS_ACCESSIBILITY.format(host=permissions.host_name())
    flags, code = 0, None
    for k in keys:
        k = k.lower()
        if k in MODIFIERS:
            flags |= MODIFIERS[k]
        elif k in KEYCODES:
            code = KEYCODES[k]
        else:
            return False, f"I don't know the key “{k}”."
    if code is None:
        return False, "No key to press."
    return (system.post_key(code, flags), "ok")


def paste_secret(text: str) -> tuple[bool, str]:
    """Paste text through the clipboard (never typed key by key), then wipe the clipboard."""
    if not clipboard_set(text):
        return False, "I couldn't use the clipboard."
    try:
        return hotkey("cmd", "v")
    finally:
        threading.Timer(0.6, clipboard_clear).start()


# ── power ──────────────────────────────────────────────────────────────────────

_pending: dict[str, threading.Timer] = {}


def power(action: str) -> tuple[bool, str]:
    """sleep | lock | restart | shutdown. Restart and shutdown are the Mac's normal ones (apps may ask to save)."""
    if action == "sleep":
        rc, _, _ = proc.run(["/usr/bin/pmset", "sleepnow"], 10)
        return rc == 0, "Putting the Mac to sleep."
    if action == "lock":
        ok, msg = system.lock_screen()
        return ok, "Screen locked." if ok else msg
    verb = {"restart": "restart", "shutdown": "shut down"}.get(action)
    if verb is None:
        return False, "Not a power action."
    rc, _, _ = proc.osascript(f'tell application "System Events" to {verb}', 15)
    return rc == 0, ("Restarting now — save your work." if action == "restart" else "Shutting down now.") if rc == 0 \
        else f"The Mac wouldn't {verb} (an app may be asking to save)."


def schedule_power(action: str, seconds: float = 5.0) -> str:
    """Restart/shut down after a short delay, so “cancel” still has a chance (like the Windows version)."""
    cancel_power()
    t = threading.Timer(seconds, lambda: (_pending.pop("t", None), power(action)))
    t.daemon = True
    _pending["t"] = t
    t.start()
    return ("Restarting in %d seconds — save your work." if action == "restart"
            else "Shutting down in %d seconds.") % int(seconds)


def cancel_power() -> bool:
    t = _pending.pop("t", None)
    if t is None:
        return False
    t.cancel()
    return True


# ── sound & notifications ──────────────────────────────────────────────────────

def beep() -> bool:
    return proc.spawn([AFPLAY, TINK])


def notify(title: str, body: str) -> bool:
    return system.notify(title, body)


# ── Spotify / Music ────────────────────────────────────────────────────────────

def now_playing() -> str | None:
    """'Song — Artist' from Spotify (or the Music app), or None. Asks the Mac's “control Spotify” question once."""
    for app in ("Spotify", "Music"):
        if app not in running_apps(200):
            continue
        script = (f'tell application "{app}" to if player state is playing then '
                  f'return (name of current track) & " — " & (artist of current track)')
        rc, out, _ = proc.osascript(script, 6)
        if rc == 0 and out.strip():
            return out.strip()
    return None


def spotify_command(cmd: str) -> bool:
    """playpause | next track | previous track — for Spotify, only if it is running."""
    if cmd not in ("playpause", "next track", "previous track"):
        return False
    if "Spotify" not in running_apps(200):
        return False
    return proc.osascript(f'tell application "Spotify" to {cmd}', 6)[0] == 0


# ── pictures of the screen ─────────────────────────────────────────────────────

def capture_screen(path: str, region: tuple[int, int, int, int] | None = None, jpeg: bool = False) -> bool:
    """Save a picture of the screen (or a part of it: x, y, w, h in points). Needs Screen Recording."""
    cmd = [proc.SCREENCAPTURE, "-x"]
    if jpeg:
        cmd += ["-t", "jpg"]
    if region:
        cmd += ["-R", "%d,%d,%d,%d" % region]
    cmd.append(str(path))
    rc, _, _ = proc.run(cmd, 15)
    try:
        return rc == 0 and Path(path).is_file() and Path(path).stat().st_size > 0
    except OSError:
        return False


def capture_front_window(path: str) -> bool:
    """A picture of just the front window (sharper text, fewer pixels)."""
    q, appkit = native.get("Quartz"), native.get("AppKit")
    if q is None or appkit is None:
        return capture_screen(path)
    try:
        pid = int(appkit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())
        for w in q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
                                              q.kCGNullWindowID) or []:
            if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                rc, _, _ = proc.run([proc.SCREENCAPTURE, "-x", "-o", "-l", str(int(w["kCGWindowNumber"])), str(path)], 15)
                if rc == 0 and Path(path).is_file() and Path(path).stat().st_size > 0:
                    return True
    except Exception:
        pass
    return capture_screen(path)


# ── processes ──────────────────────────────────────────────────────────────────

def pids_with_argument(fragment: str) -> list[int]:
    """Process ids whose command line contains `fragment` (used to close a browser window we opened)."""
    rc, out, _ = proc.run([PGREP, "-f", "--", fragment], 5)
    return [int(x) for x in out.split() if x.isdigit()] if rc == 0 else []


def window_titles(limit: int = 200) -> list[str]:
    """Titles of the windows on screen. Empty unless Screen Recording is on (macOS hides titles otherwise)."""
    q = native.get("Quartz")
    if q is None or permissions.screen_recording_status() != permissions.GRANTED:
        return []
    try:
        windows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
                                               q.kCGNullWindowID) or []
        return [t for t in (str(w.get("kCGWindowName") or "").strip() for w in windows) if t][:limit]
    except Exception:
        return []


def any_window_title_has(words) -> bool:
    for t in window_titles():
        low = t.lower()
        if 3 < len(t) < 120 and any(w in low for w in words):
            return True
    return False


def foreground_window() -> tuple:
    """((left, top, right, bottom), title) of the front window in screen points, or (None, "") when it can't be found."""
    q, appkit = native.get("Quartz"), native.get("AppKit")
    if q is None or appkit is None:
        return None, ""
    try:
        pid = int(appkit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())
        for w in q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
                                              q.kCGNullWindowID) or []:
            if int(w.get("kCGWindowOwnerPID", -1)) == pid and int(w.get("kCGWindowLayer", 1)) == 0:
                b = w.get("kCGWindowBounds") or {}
                box = (int(b["X"]), int(b["Y"]), int(b["X"] + b["Width"]), int(b["Y"] + b["Height"]))
                if box[2] - box[0] < 80 or box[3] - box[1] < 80:
                    return None, str(w.get("kCGWindowName") or "")
                return box, str(w.get("kCGWindowName") or "")
    except Exception:
        pass
    return None, ""


NEEDS_SCREEN = ("I can't see the screen yet. Allow “{host}” in System Settings → Privacy & Security → Screen Recording, "
                "then quit and reopen G.I.L. and ask again.")


def grab(bbox=None):
    """A PIL picture of the screen, or of bbox = (left, top, right, bottom) in points. Raises OSError with a plain
    sentence when the Mac won't allow it (the first time, this is also what makes macOS ask)."""
    import tempfile
    from PIL import Image
    if permissions.screen_recording_status() == permissions.DENIED:
        try:
            permissions.request_screen_recording()
        except Exception:
            pass
        raise OSError(NEEDS_SCREEN.format(host=permissions.host_name()))
    fd, path = tempfile.mkstemp(prefix="gil_screen_", suffix=".png")
    os.close(fd)
    try:
        if not capture_screen(path):
            raise OSError("The Mac wouldn't take a picture of the screen.")
        img = Image.open(path)
        img.load()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    img = img.convert("RGB")
    if bbox:
        width_pts = system_screen_size()[0] or img.width
        k = img.width / width_pts                                    # a Retina screen has 2 pixels per point
        l, t, r, b = (int(v * k) for v in bbox)
        img = img.crop((max(0, l), max(0, t), min(img.width, r), min(img.height, b)))
    return img


IOREG = "/usr/sbin/ioreg"
_IDLE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def idle_seconds() -> float:
    """Seconds since the last key or mouse movement anywhere on this Mac (0 if it can't be read)."""
    rc, out, _ = proc.run([IOREG, "-c", "IOHIDSystem", "-d", "4"], 5)
    if rc == 0:
        m = _IDLE.search(out)
        if m:
            return int(m.group(1)) / 1e9
    return 0.0
