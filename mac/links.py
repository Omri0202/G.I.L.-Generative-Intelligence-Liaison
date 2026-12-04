"""
mac/links.py — open a link or an app the way the user set it up (the Mac side of gesture_links.py).

The honest part about "signed in":
  * Chrome, Edge and Brave keep each person's logins in a *profile*; `open -na "Google Chrome" --args
    --profile-directory=…` opens the page in the profile the user picked, so Gmail opens as the inbox.
  * Safari and Firefox have no way to choose a profile from outside. Links open in whichever profile
    they are currently using — which is normally the one the user is signed in with — and the setup
    page says so instead of pretending otherwise.

Nothing here reads cookies or passwords. Everything goes to `open` as an argument list.
"""

from __future__ import annotations

import os
import plistlib
from pathlib import Path
from urllib.parse import urlparse

from . import proc

_BLOCKED = {"javascript", "data", "vbscript", "file", "blob", "about"}


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _app_support(*parts: str) -> Path:
    return _home() / "Library" / "Application Support" / Path(*parts)


#: id → what `open -a` calls it, where it lives, and where its profiles are listed.
BROWSERS = {
    "chrome":  {"name": "Google Chrome",  "app": "Google Chrome",  "chromium": True,
                "bundle": "com.google.chrome",   "data": ("Google", "Chrome")},
    "edge":    {"name": "Microsoft Edge", "app": "Microsoft Edge", "chromium": True,
                "bundle": "com.microsoft.edgemac", "data": ("Microsoft Edge",)},
    "brave":   {"name": "Brave",          "app": "Brave Browser",  "chromium": True,
                "bundle": "com.brave.browser",   "data": ("BraveSoftware", "Brave-Browser")},
    "firefox": {"name": "Firefox",        "app": "Firefox",        "chromium": False,
                "bundle": "org.mozilla.firefox", "data": None},
    "safari":  {"name": "Safari",         "app": "Safari",         "chromium": False,
                "bundle": "com.apple.safari",    "data": None},
}
_BY_BUNDLE = {spec["bundle"]: bid for bid, spec in BROWSERS.items()}


SYSTEM_APPLICATIONS = Path("/Applications")          # a variable so the tests can look somewhere else


def app_path(browser_id: str) -> Path | None:
    """Where the browser is installed, or None. Safari is part of macOS."""
    spec = BROWSERS[browser_id]
    for base in (SYSTEM_APPLICATIONS, _home() / "Applications"):
        p = base / f"{spec['app']}.app"
        if p.is_dir():
            return p
    if browser_id == "safari":
        return Path("/Applications/Safari.app")
    return None


def profiles(browser_id: str) -> list[dict]:
    """{dir, name, email} for each profile of a Chromium browser, most recently used first."""
    spec = BROWSERS.get(browser_id)
    if not spec or not spec["chromium"] or not spec["data"]:
        return []
    import gesture_links
    return gesture_links.profiles_from_local_state(_app_support(*spec["data"]) / "Local State")


def default_browser() -> str:
    """The id of the browser the Mac opens web links with ('safari' when nothing else is chosen)."""
    plist = _home() / "Library" / "Preferences" / "com.apple.LaunchServices" / "com.apple.launchservices.secure.plist"
    try:
        with open(plist, "rb") as fh:
            handlers = plistlib.load(fh).get("LSHandlers") or []
    except (OSError, ValueError, plistlib.InvalidFileException):
        return "safari"
    for h in handlers:
        if isinstance(h, dict) and str(h.get("LSHandlerURLScheme", "")).lower() in ("https", "http"):
            bid = _BY_BUNDLE.get(str(h.get("LSHandlerRoleAll", "")).lower())
            if bid:
                return bid
    return "safari"


def installed_browsers() -> list[dict]:
    """[{id, name, default, profiles}] — the same shape the setup page already knows."""
    default = default_browser()
    out = []
    for bid, spec in BROWSERS.items():
        if app_path(bid) is None:
            continue
        out.append({"id": bid, "name": spec["name"], "default": bid == default,
                    "profiles": profiles(bid), "can_pick_profile": spec["chromium"]})
    out.sort(key=lambda b: not b["default"])
    return out


def describe(browser: str, profile: str) -> str:
    if browser in ("", "default"):
        d = default_browser()
        return BROWSERS[d]["name"] if d in BROWSERS else "Your default browser"
    spec = BROWSERS.get(browser)
    if not spec:
        return "Your default browser"
    for p in profiles(browser):
        if p["dir"] == profile:
            who = f"{p['name']} ({p['email']})" if p["email"] else p["name"]
            return f"{spec['name']} · {who}"
    if not spec["chromium"]:
        return f"{spec['name']} (your current profile)"
    return spec["name"]


def google_account(browser: str, profile: str) -> str:
    for p in profiles(browser):
        if p["dir"] == profile:
            return p["email"]
    return ""


# ── opening ───────────────────────────────────────────────────────────────────

def _safe_url(url: str) -> str:
    p = urlparse(url or "")
    if p.scheme not in ("http", "https") or not p.hostname or any(c in url for c in ' \r\n"<>'):
        raise ValueError("not a web link")
    return url


def open_url(url: str, browser: str = "default", profile: str = "") -> tuple[bool, str]:
    try:
        url = _safe_url(url)
    except ValueError:
        return False, "That isn't a web link I can open."
    spec = BROWSERS.get(browser)
    if spec and app_path(browser) is not None:
        if spec["chromium"] and profile and profile in {p["dir"] for p in profiles(browser)}:
            # -n: a new `open` even if the browser is running, otherwise the profile flag is dropped
            rc, _, _ = proc.run([proc.OPEN, "-na", spec["app"], "--args", f"--profile-directory={profile}", url], 10)
        else:
            rc, _, _ = proc.run([proc.OPEN, "-a", spec["app"], url], 10)
        if rc == 0:
            return True, "Opened in " + describe(browser, profile)
    rc, _, _ = proc.run([proc.OPEN, url], 10)
    if rc == 0:
        return True, "Opened in " + describe("default", "")
    return False, "I couldn't open your browser."


def open_app(target: str) -> tuple[bool, str]:
    """An app by name ('Spotify'), by path (/Applications/X.app) or its own link (whatsapp://)."""
    target = (target or "").strip()
    if not target:
        return False, "No app chosen."
    if target.startswith("-"):
        return False, "That isn't an app I can open."
    scheme = urlparse(target).scheme.lower() if ":" in target else ""
    if scheme and (target[len(scheme):len(scheme) + 1] == ":") and not target.startswith(("/", "~")):
        if scheme in _BLOCKED:
            return False, f"I won't open {scheme}: links."
        rc, _, _ = proc.run([proc.OPEN, target], 10)
        return (rc == 0), (f"Opened {scheme}" if rc == 0 else f"No app on this Mac opens {scheme}: links.")
    if target.startswith(("/", "~")):
        path = Path(os.path.expanduser(target))
        if path.suffix.lower() != ".app" or not path.is_dir():
            return False, "I can only open apps (…app) from a path."
        rc, _, _ = proc.run([proc.OPEN, str(path)], 15)
        return (rc == 0), (f"Opened {path.stem}" if rc == 0 else f"I couldn't open {path.stem}.")
    rc, _, err = proc.run([proc.OPEN, "-a", target], 15)
    if rc == 0:
        return True, f"Opened {target}"
    return False, f"I couldn't find an app called “{target}” on this Mac."


def open_binding(binding: dict, prefs: dict) -> tuple[bool, str]:
    kind = binding.get("type")
    if kind == "open_url":
        return open_url(binding.get("target", ""), prefs.get("browser", "default"), prefs.get("profile", ""))
    if kind == "open_app":
        return open_app(binding.get("target", ""))
    return False, "Nothing to open."
