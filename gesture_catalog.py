"""
gesture_catalog.py — Project G.I.L.

What the gestures are, what each one can do, and where the user's choices live.

The gestures themselves are fixed by G.I.L. — they're what the camera is tuned
to recognise. The user only chooses what each one DOES: a quick action, a
website (a link they paste), or an app.

The choices live in data/gesture_prefs.json. That file is untracked on purpose:
it's personal (links, which browser profile is signed in). The older
data/gesture_config.json is only READ — once, to carry an existing setup over —
and never written again.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlparse

import gilplat

ROOT        = Path(__file__).parent
DATA_DIR    = gilplat.data_dir()          # Windows: data/ beside the code. Mac: ~/Library/Application Support/G.I.L.
PREFS_FILE  = DATA_DIR / "gesture_prefs.json"
LEGACY_FILE = DATA_DIR / "gesture_config.json"

# ── The gestures G.I.L. recognises (fixed — chosen by us, not the user) ───────

#: Gestures whose action the user chooses, in the order the setup walks through.
GESTURES = [
    {"id": "thumbs_up",   "name": "Thumbs up",     "icon": "👍",
     "how": "Make a fist and point your thumb up."},
    {"id": "thumbs_down", "name": "Thumbs down",   "icon": "👎",
     "how": "Make a fist and point your thumb down."},
    {"id": "open_hand",   "name": "Open hand",     "icon": "🖐️",
     "how": "Spread all five fingers, palm towards the camera."},
    {"id": "fist",        "name": "Fist",          "icon": "✊",
     "how": "Close your hand into a fist."},
    {"id": "peace",       "name": "Peace",         "icon": "✌️",
     "how": "Raise your index and middle fingers, fold the rest."},
    {"id": "three_up",    "name": "Three fingers", "icon": "3️⃣",
     "how": "Raise index, middle and ring fingers, fold your little finger."},
    {"id": "rock_on",     "name": "Rock on",       "icon": "🤘",
     "how": "Raise your index and little fingers, fold the others."},
    {"id": "call_me",     "name": "Call me",       "icon": "🤙",
     "how": "Raise only your little finger (thumb out is fine)."},
]
GESTURE_IDS = [g["id"] for g in GESTURES]

#: Gestures G.I.L. owns. Shown in the guide, never editable.
FIXED = [
    {"id": "index_point", "name": "Point",           "icon": "☝️",
     "does": "Cursor mode — your index finger moves the mouse."},
    {"id": "pinch",       "name": "Pinch",           "icon": "🤏",
     "does": "In cursor mode: click. Hold the pinch and move to drag."},
    {"id": "peace_cursor", "name": "Peace (cursor)", "icon": "✌️",
     "does": "In cursor mode: right-click."},
    {"id": "fist_cursor", "name": "Fist (cursor)",   "icon": "✊",
     "does": "In cursor mode: leave cursor mode."},
    {"id": "fist_fist",   "name": "Two fists",       "icon": "✊✊",
     "does": "Lock the screen."},
    {"id": "thumbs_thumbs", "name": "Two thumbs up", "icon": "👍👍",
     "does": "Volume to maximum."},
    {"id": "hands_hands", "name": "Two open hands",  "icon": "🖐️🖐️",
     "does": "Show the desktop."},
]

#: What the Hand check asks for, in order. Each id is the label the camera process
#: should produce for that pose — so a pose "passes" when the camera says its own id.
CHECK_POSES = [
    {"id": "fist", "name": "Fist", "icon": "✊",
     "how": "Close your hand into a fist, knuckles toward the camera."},
    {"id": "thumbs_up", "name": "Thumbs up", "icon": "👍",
     "how": "Make a fist and point your thumb up."},
    {"id": "thumbs_down", "name": "Thumbs down", "icon": "👎",
     "how": "Make a fist and point your thumb down."},
    {"id": "pinch", "name": "Pinch", "icon": "🤏",
     "how": "Touch your thumb tip to your index fingertip, like a click."},
    {"id": "index_point", "name": "Point", "icon": "☝️",
     "how": "Raise only your index finger."},
    {"id": "open_hand", "name": "Open hand", "icon": "🖐️",
     "how": "Spread all five fingers, palm towards the camera."},
    {"id": "peace", "name": "Peace", "icon": "✌️",
     "how": "Raise your index and middle fingers, fold the rest."},
    {"id": "three_up", "name": "Three fingers", "icon": "3️⃣",
     "how": "Raise index, middle and ring fingers, fold your little finger."},
    {"id": "rock_on", "name": "Rock on", "icon": "🤘",
     "how": "Raise your index and little fingers, fold the others."},
    {"id": "call_me", "name": "Call me", "icon": "🤙",
     "how": "Raise only your little finger (thumb out is fine)."},
]

# ── What a gesture can do ─────────────────────────────────────────────────────

_QUICK_ALL = [
    {"id": "volume_up",    "label": "Volume up",          "group": "Sound",   "icon": "🔊"},
    {"id": "volume_down",  "label": "Volume down",        "group": "Sound",   "icon": "🔉"},
    {"id": "mute_toggle",  "label": "Mute / unmute",      "group": "Sound",   "icon": "🔇"},
    {"id": "play_pause",   "label": "Play / pause",       "group": "Media",   "icon": "⏯️"},
    {"id": "next_track",   "label": "Next track",         "group": "Media",   "icon": "⏭️"},
    {"id": "prev_track",   "label": "Previous track",     "group": "Media",   "icon": "⏮️"},
    {"id": "screenshot",   "label": "Screenshot",         "group": "Screen",  "icon": "📸"},
    {"id": "show_desktop", "label": "Show desktop",       "group": "Screen",  "icon": "🖥️"},
    {"id": "lock_screen",  "label": "Lock the screen",    "group": "Screen",  "icon": "🔒"},
    {"id": "open_chat",    "label": "Open G.I.L. chat",   "group": "G.I.L.",  "icon": "💬"},
    {"id": "dnd_toggle",   "label": "Do not disturb",     "group": "G.I.L.",  "icon": "🌙"},
    {"id": "announce",     "label": "G.I.L. says it's listening", "group": "G.I.L.", "icon": "📣"},
    {"id": "gestures_off", "label": "Turn gestures off",  "group": "G.I.L.",  "icon": "⏻"},
]

#: Quick actions with no Mac equivalent: Do not disturb is a G.I.L. mode on Windows, the chat
#: and the spoken "I'm listening" belong to the full Windows app.
MAC_UNAVAILABLE = {"dnd_toggle", "open_chat", "announce"}


def quick_for(mac: bool) -> list:
    """The quick actions this OS can really do."""
    return [q for q in _QUICK_ALL if not (mac and q["id"] in MAC_UNAVAILABLE)]


QUICK = quick_for(gilplat.IS_MAC)
QUICK_BY_ID = {q["id"]: q for q in QUICK}

#: One-tap websites. "google" = signed in through the browser profile's Google account.
SITES = [
    {"name": "Gmail",           "url": "https://mail.google.com/mail/u/0/#inbox", "icon": "✉️", "google": True},
    {"name": "Google Calendar", "url": "https://calendar.google.com/",            "icon": "📅", "google": True},
    {"name": "Google Drive",    "url": "https://drive.google.com/",               "icon": "📁", "google": True},
    {"name": "YouTube",         "url": "https://www.youtube.com/",                "icon": "▶️", "google": True},
    {"name": "WhatsApp Web",    "url": "https://web.whatsapp.com/",               "icon": "💬", "google": False},
    {"name": "ChatGPT",         "url": "https://chatgpt.com/",                    "icon": "🤖", "google": False},
    {"name": "Claude",          "url": "https://claude.ai/",                      "icon": "✳️", "google": False},
    {"name": "GitHub",          "url": "https://github.com/",                     "icon": "🐙", "google": False},
    {"name": "Spotify",         "url": "https://open.spotify.com/",               "icon": "🎧", "google": False},
    {"name": "Netflix",         "url": "https://www.netflix.com/browse",          "icon": "🎬", "google": False},
    {"name": "Maps",            "url": "https://www.google.com/maps",             "icon": "🗺️", "google": True},
    {"name": "LinkedIn",        "url": "https://www.linkedin.com/feed/",          "icon": "💼", "google": False},
]

#: One-tap apps — names G.I.L.'s app launcher already resolves.
_APPS_WIN = [
    {"name": "WhatsApp",      "target": "whatsapp", "icon": "💬"},
    {"name": "Spotify",       "target": "spotify",  "icon": "🎧"},
    {"name": "Discord",       "target": "discord",  "icon": "🎮"},
    {"name": "VS Code",       "target": "vscode",   "icon": "🧑‍💻"},
    {"name": "File Explorer", "target": "explorer", "icon": "🗂️"},
    {"name": "Notepad",       "target": "notepad",  "icon": "📝"},
    {"name": "Calculator",    "target": "calc",     "icon": "🧮"},
]
#: …and on a Mac, where the target is the app's name as Finder shows it (`open -a`).
_APPS_MAC = [
    {"name": "WhatsApp",      "target": "WhatsApp",            "icon": "💬"},
    {"name": "Spotify",       "target": "Spotify",             "icon": "🎧"},
    {"name": "Discord",       "target": "Discord",             "icon": "🎮"},
    {"name": "VS Code",       "target": "Visual Studio Code",  "icon": "🧑‍💻"},
    {"name": "Finder",        "target": "Finder",              "icon": "🗂️"},
    {"name": "Notes",         "target": "Notes",               "icon": "📝"},
    {"name": "Calculator",    "target": "Calculator",          "icon": "🧮"},
]
APPS = _APPS_MAC if gilplat.IS_MAC else _APPS_WIN

#: How long a gesture must be held before it fires.
HOLD_CHOICES = {"quick": 0.7, "normal": 1.0, "careful": 1.6}

_DEFAULT_BINDINGS_WIN = {
    "thumbs_up":   {"type": "builtin", "action": "volume_up",   "label": "Volume up"},
    "thumbs_down": {"type": "builtin", "action": "volume_down", "label": "Volume down"},
    "open_hand":   {"type": "builtin", "action": "play_pause",  "label": "Play / pause"},
    "fist":        {"type": "builtin", "action": "mute_toggle", "label": "Mute / unmute"},
    "peace":       {"type": "builtin", "action": "screenshot",  "label": "Screenshot"},
    "three_up":    {"type": "builtin", "action": "next_track",  "label": "Next track"},
    "rock_on":     {"type": "builtin", "action": "dnd_toggle",  "label": "Do not disturb"},
    "call_me":     {"type": "builtin", "action": "prev_track",  "label": "Previous track"},
}


def default_bindings_for(mac: bool) -> dict:
    """What each gesture does until the user chooses. On a Mac "Rock on" can't be Do not
    disturb, so it shows the desktop instead."""
    out = {gid: dict(b) for gid, b in _DEFAULT_BINDINGS_WIN.items()}
    if mac:
        out["rock_on"] = {"type": "builtin", "action": "show_desktop", "label": "Show desktop"}
    return out


DEFAULT_BINDINGS = default_bindings_for(gilplat.IS_MAC)

DEFAULT_PREFS = {
    "startup":    "ask",       # ask | on | off — what G.I.L. does when it starts
    "setup_done": False,       # has the guided setup been finished (or skipped)
    "browser":    "default",   # default | chrome | edge | brave | firefox
    "profile":    "",          # the browser profile folder the user is signed in with
    "hold":       "normal",    # quick | normal | careful
    "badge_pos":  "",          # "x,y" — where the user dragged the on-screen badge
}

# ── Reading a link or an app out of what the user typed ───────────────────────

_SCHEME   = re.compile(r"^([a-z][a-z0-9+.\-]*):", re.I)
_DOMAIN   = re.compile(r"^(?:[a-z0-9\-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#].*)?$", re.I)
_PATH     = re.compile(r"^(?:[a-z]:[\\/]|\\\\)", re.I)
_BLOCKED  = {"javascript", "data", "vbscript", "file", "blob", "about", "ms-msdt", "search-ms"}
_POSIX_PATH = re.compile(r"^(?:/|~/)")                 # /Applications/Foo.app on a Mac
_SHELL_BAD = set('&|<>^`%"\r\n;')

_NICE_HOSTS = {
    "mail.google.com": "Gmail", "calendar.google.com": "Google Calendar",
    "drive.google.com": "Google Drive", "docs.google.com": "Google Docs",
    "keep.google.com": "Google Keep", "web.whatsapp.com": "WhatsApp Web",
    "youtube.com": "YouTube", "open.spotify.com": "Spotify", "github.com": "GitHub",
    "chatgpt.com": "ChatGPT", "claude.ai": "Claude", "netflix.com": "Netflix",
    "linkedin.com": "LinkedIn", "x.com": "X", "twitter.com": "X",
    "instagram.com": "Instagram", "facebook.com": "Facebook",
}


class BindingError(ValueError):
    """What the user typed can't be used — the message says why, in plain words."""


def site_label(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in _NICE_HOSTS:
        return _NICE_HOSTS[host]
    if host.endswith(".google.com") or host == "google.com":
        return "Google"
    name = host.split(".")[0] if host else url[:24]
    return name.capitalize() if name else url[:24]


def is_google(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "google.com" or host.endswith(".google.com") or host.endswith("youtube.com")


def parse_target(text: str) -> dict:
    """Make sense of what the user pasted or typed.

    Returns {"type": "open_url" | "open_app", "target", "label"}, or raises
    BindingError. Anything that could run code (javascript:, data:, file:) or
    that carries shell metacharacters is refused — the target is opened for the
    user, never interpreted.
    """
    raw = (text or "").strip()
    if not raw:
        raise BindingError("Paste a link or type an app name.")
    if len(raw) > 600:
        raise BindingError("That's too long to be a link.")
    if any(ord(c) < 32 for c in raw):
        raise BindingError("That has characters a link can't have.")

    m = _SCHEME.match(raw)
    if m and not _PATH.match(raw):
        scheme = m.group(1).lower()
        if scheme in _BLOCKED:
            raise BindingError(f"I won't open {scheme}: links.")
        if scheme in ("http", "https"):
            p = urlparse(raw)
            if not p.hostname:
                raise BindingError("That link has no website in it.")
            if " " in raw:
                raise BindingError("A link can't contain spaces.")
            return {"type": "open_url", "target": raw, "label": site_label(raw)}
        # an app's own link: whatsapp://, spotify:, ms-settings:
        if any(c in _SHELL_BAD for c in raw) or " " in raw:
            raise BindingError("That app link has characters I can't use.")
        return {"type": "open_app", "target": raw, "label": scheme.replace("-", " ").title()}

    if " " not in raw and _DOMAIN.match(raw):
        url = "https://" + raw
        return {"type": "open_url", "target": url, "label": site_label(url)}

    if any(c in _SHELL_BAD for c in raw):
        raise BindingError("App names can't contain & | < > ^ % or quotes.")
    if _PATH.match(raw) or _POSIX_PATH.match(raw):
        named = (PureWindowsPath if _PATH.match(raw) else PurePosixPath)(raw)       # a C:\... path is read the same on a Mac
        return {"type": "open_app", "target": raw, "label": named.stem or raw}
    return {"type": "open_app", "target": raw, "label": raw[:30].title() if raw.islower() else raw[:30]}


def clean_binding(raw: dict) -> dict:
    """Validate a binding from the UI and return the form that's stored."""
    if not isinstance(raw, dict):
        raise BindingError("That isn't a valid choice.")
    kind = str(raw.get("type") or "")
    if kind == "none":
        return {"type": "none", "label": "Nothing"}
    if kind == "builtin":
        action = str(raw.get("action") or "")
        if action not in QUICK_BY_ID:
            raise BindingError("I don't know that quick action.")
        return {"type": "builtin", "action": action, "label": QUICK_BY_ID[action]["label"]}
    if kind in ("open_url", "open_app"):
        parsed = parse_target(str(raw.get("target") or ""))
        out = {"type": parsed["type"], "target": parsed["target"],
               "label": (str(raw.get("label") or "").strip()[:40] or parsed["label"])}
        if kind == "open_url" and parsed["type"] != "open_url":
            raise BindingError("That doesn't look like a website link.")
        if raw.get("signed_in") in (True, False):
            out["signed_in"] = bool(raw["signed_in"])
        return out
    raise BindingError("Choose what this gesture should do.")


# ── Where the choices live ────────────────────────────────────────────────────

_lock = threading.RLock()
_cache = {"key": None, "state": None}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _legacy_bindings() -> dict:
    """The old file's bindings, cleaned — its labels were cut off mid-word."""
    out = {}
    for gid, raw in (_read_json(LEGACY_FILE).get("gestures") or {}).items():
        if gid not in GESTURE_IDS or not isinstance(raw, dict):
            continue
        try:
            kind = raw.get("type", "builtin")
            if kind == "builtin" and raw.get("action") in QUICK_BY_ID:
                out[gid] = clean_binding({"type": "builtin", "action": raw["action"]})
            elif kind in ("open_url", "open_app") and raw.get("target"):
                out[gid] = clean_binding({"type": kind, "target": raw["target"]})
        except BindingError:
            continue
    return out


def _stamp() -> tuple:
    def mt(p: Path):
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0
    return (mt(PREFS_FILE), mt(LEGACY_FILE))


def load() -> dict:
    """{"prefs": {...}, "bindings": {gesture_id: binding}} — defaults filled in.

    A person who set gestures up the old way keeps what they had: the old file
    seeds the bindings until they save one here."""
    with _lock:
        key = (str(PREFS_FILE), _stamp())
        if _cache["key"] == key and _cache["state"] is not None:
            return json.loads(json.dumps(_cache["state"]))
        saved = _read_json(PREFS_FILE)
        prefs = dict(DEFAULT_PREFS)
        prefs.update({k: v for k, v in (saved.get("prefs") or {}).items() if k in DEFAULT_PREFS})
        bindings = {gid: dict(b) for gid, b in DEFAULT_BINDINGS.items()}
        if "bindings" not in saved:
            bindings.update(_legacy_bindings())
        else:
            for gid, raw in (saved.get("bindings") or {}).items():
                if gid in GESTURE_IDS:
                    try:
                        bindings[gid] = clean_binding(raw)
                    except BindingError:
                        pass
        if prefs["hold"] not in HOLD_CHOICES:
            prefs["hold"] = "normal"
        if prefs["startup"] not in ("ask", "on", "off"):
            prefs["startup"] = "ask"
        state = {"prefs": prefs, "bindings": bindings}
        _cache["key"], _cache["state"] = key, state
        return json.loads(json.dumps(state))


def _write(state: dict) -> None:
    PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PREFS_FILE.with_name(PREFS_FILE.name + ".part")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PREFS_FILE)
    _cache["key"] = None


def bindings() -> dict:
    return load()["bindings"]


def prefs() -> dict:
    return load()["prefs"]


def set_binding(gesture_id: str, raw: dict) -> dict:
    if gesture_id not in GESTURE_IDS:
        raise BindingError("That isn't one of G.I.L.'s gestures.")
    binding = clean_binding(raw)
    with _lock:
        state = load()
        state["bindings"][gesture_id] = binding
        _write(state)
    return binding


def set_pref(key: str, value) -> None:
    if key not in DEFAULT_PREFS:
        raise BindingError("Unknown setting.")
    if key == "hold" and value not in HOLD_CHOICES:
        raise BindingError("Choose quick, normal or careful.")
    if key == "startup" and value not in ("ask", "on", "off"):
        raise BindingError("Choose ask, on or off.")
    if key in ("browser", "profile"):
        value = str(value or "")[:80]
        if any(c in value for c in '\\/"<>|:*?\r\n') and key == "profile":
            raise BindingError("That isn't a browser profile.")
    if key == "setup_done":
        value = bool(value)
    if key == "badge_pos":
        value = str(value or "")
        if value and not re.fullmatch(r"-?\d{1,5},-?\d{1,5}", value):
            raise BindingError("That isn't a screen position.")
    with _lock:
        state = load()
        state["prefs"][key] = value
        _write(state)


def reset_bindings() -> None:
    with _lock:
        state = load()
        state["bindings"] = {gid: dict(b) for gid, b in DEFAULT_BINDINGS.items()}
        _write(state)


def hold_scale() -> float:
    return HOLD_CHOICES.get(prefs()["hold"], 1.0)
