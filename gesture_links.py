"""
gesture_links.py — Project G.I.L.

Opens a gesture's link in the browser profile the user is ALREADY signed in
with — so Gmail opens as the inbox, not a login page.

Why a profile and not just "the default browser": a browser keeps its logins
per profile. `webbrowser.open` lands in whichever profile Windows happens to
pick, which is often not the one with the user's accounts. Chrome, Edge and
Brave take `--profile-directory`, so the setup lets the user choose the profile
they use every day (shown by its Google account) and every link opens there.

Nothing here reads cookies or passwords. The browser keeps its own sessions;
G.I.L. only chooses which profile opens the page.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import gesture_platform
from logger import get as _get_log

log = _get_log("gesture.links")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _env(name: str) -> str:
    return os.environ.get(name, "")


def _candidates(*parts: tuple[str, str]) -> list[Path]:
    return [Path(_env(var)) / rel for var, rel in parts if _env(var)]


#: id → display name, program files, and the folder holding "Local State".
BROWSERS = {
    "chrome": {
        "name": "Google Chrome",
        "exe": _candidates(("ProgramFiles", r"Google\Chrome\Application\chrome.exe"),
                           ("ProgramFiles(x86)", r"Google\Chrome\Application\chrome.exe"),
                           ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe")),
        "data": ("LOCALAPPDATA", r"Google\Chrome\User Data"),
        "chromium": True,
    },
    "edge": {
        "name": "Microsoft Edge",
        "exe": _candidates(("ProgramFiles(x86)", r"Microsoft\Edge\Application\msedge.exe"),
                           ("ProgramFiles", r"Microsoft\Edge\Application\msedge.exe")),
        "data": ("LOCALAPPDATA", r"Microsoft\Edge\User Data"),
        "chromium": True,
    },
    "brave": {
        "name": "Brave",
        "exe": _candidates(("ProgramFiles", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
                           ("ProgramFiles(x86)", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
                           ("LOCALAPPDATA", r"BraveSoftware\Brave-Browser\Application\brave.exe")),
        "data": ("LOCALAPPDATA", r"BraveSoftware\Brave-Browser\User Data"),
        "chromium": True,
    },
    "firefox": {
        "name": "Firefox",
        "exe": _candidates(("ProgramFiles", r"Mozilla Firefox\firefox.exe"),
                           ("ProgramFiles(x86)", r"Mozilla Firefox\firefox.exe")),
        "data": None,
        "chromium": False,
    },
}

_PROGID_TO_BROWSER = (("ChromeHTML", "chrome"), ("MSEdgeHTM", "edge"),
                      ("BraveHTML", "brave"), ("FirefoxURL", "firefox"))


# ── What's installed ──────────────────────────────────────────────────────────

def _find_exe(browser_id: str) -> str:
    for p in BROWSERS[browser_id]["exe"]:
        if p.is_file():
            return str(p)
    return ""


def _profiles(browser_id: str) -> list[dict]:
    """Chromium profiles, most recently used first: {dir, name, email}."""
    spec = BROWSERS[browser_id]
    if not spec["chromium"] or not spec["data"] or not _env(spec["data"][0]):
        return []
    return profiles_from_local_state(Path(_env(spec["data"][0])) / spec["data"][1] / "Local State")


def profiles_from_local_state(local_state: Path) -> list[dict]:
    """The profiles a Chromium browser lists in its 'Local State' file, most recently used
    first: {dir, name, email}. Shared with the Mac side (mac/links.py)."""
    try:
        info = json.loads(local_state.read_text(encoding="utf-8")).get("profile", {})
    except (OSError, ValueError, AttributeError):
        return []
    cache = info.get("info_cache") or {}
    last_used = info.get("last_used") or ""
    out = []
    for folder, meta in cache.items():
        if not isinstance(meta, dict):
            continue
        out.append({
            "dir": folder,
            "name": str(meta.get("gaia_name") or meta.get("name") or folder),
            # shown in the setup so the user can tell their accounts apart; it
            # is never written to disk by G.I.L.
            "email": str(meta.get("user_name") or ""),
        })
    out.sort(key=lambda p: (p["dir"] != last_used, not p["email"], p["dir"]))
    return out


def default_browser() -> str:
    """The id of the browser Windows opens links with ('' if it isn't one we know)."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.default_browser()
    if sys.platform != "win32":
        return ""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice")
        prog_id = winreg.QueryValueEx(key, "ProgId")[0]
    except OSError:
        return ""
    for prefix, bid in _PROGID_TO_BROWSER:
        if str(prog_id).startswith(prefix):
            return bid
    return ""


def installed_browsers() -> list[dict]:
    """[{id, name, default, profiles: [{dir, name, email}]}] for what's on this PC."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.installed_browsers()
    default = default_browser()
    out = []
    for bid, spec in BROWSERS.items():
        exe = _find_exe(bid)
        if not exe:
            continue
        out.append({"id": bid, "name": spec["name"], "default": bid == default,
                    "profiles": _profiles(bid)})
    out.sort(key=lambda b: not b["default"])
    return out


def describe(browser: str, profile: str) -> str:
    """'Google Chrome · Omri (name@gmail.com)' — what the user picked, in words."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.describe(browser, profile)
    if browser in ("", "default"):
        d = default_browser()
        return (BROWSERS[d]["name"] if d in BROWSERS else "Your default browser")
    spec = BROWSERS.get(browser)
    if not spec:
        return "Your default browser"
    for p in _profiles(browser):
        if p["dir"] == profile:
            who = f"{p['name']} ({p['email']})" if p["email"] else p["name"]
            return f"{spec['name']} · {who}"
    return spec["name"]


def google_account(browser: str, profile: str) -> str:
    """The Google account the chosen profile is signed in with, if it has one."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.google_account(browser, profile)
    for p in _profiles(browser):
        if p["dir"] == profile:
            return p["email"]
    return ""


# ── Opening things ────────────────────────────────────────────────────────────

def _safe_url(url: str) -> str:
    p = urlparse(url or "")
    if p.scheme not in ("http", "https") or not p.hostname or any(c in url for c in ' \r\n"<>'):
        raise ValueError("not a web link")
    return url


def open_url(url: str, browser: str = "default", profile: str = "") -> tuple[bool, str]:
    """Open `url` in the chosen browser profile. Returns (ok, what happened)."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.open_url(url, browser, profile)
    try:
        url = _safe_url(url)
    except ValueError:
        return False, "That isn't a web link I can open."

    spec = BROWSERS.get(browser)
    exe = _find_exe(browser) if spec else ""
    if exe:
        args = [exe]
        if spec["chromium"] and profile:
            known = {p["dir"] for p in _profiles(browser)}
            if profile in known:                 # never pass a name we didn't read from the browser
                args.append(f"--profile-directory={profile}")
        args.append(url)
        try:
            subprocess.Popen(args, creationflags=_NO_WINDOW)
            return True, "Opened in " + describe(browser, profile)
        except OSError:
            log.warning("couldn't start %s — falling back to the default browser", exe,
                        exc_info=True)
    try:
        if webbrowser.open(url):
            return True, "Opened in " + describe("default", "")
    except Exception:
        log.warning("default browser failed", exc_info=True)
    return False, "I couldn't open your browser."


def open_app(target: str) -> tuple[bool, str]:
    """Open an app by name, or an app link like whatsapp:// — through the same
    launcher the rest of G.I.L. uses."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.open_app(target)
    target = (target or "").strip()
    if not target:
        return False, "No app chosen."
    if "://" in target or (":" in target and not target[1:3] in (":\\", ":/")):
        try:
            os.startfile(target)                 # whatsapp://, spotify:, ms-settings:
            return True, "Opened " + target.split(":")[0]
        except OSError:
            return False, f"Windows has no app that opens {target.split(':')[0]}: links."
    try:
        import actions
        reply = actions.open_app(target)
    except Exception:
        log.warning("app launcher failed for %r", target, exc_info=True)
        return False, f"I couldn't open {target}."
    bad = reply.lower().startswith("could not")
    return (not bad), reply


def open_binding(binding: dict, prefs: dict) -> tuple[bool, str]:
    """Open a saved link/app binding the way the user set it up."""
    kind = binding.get("type")
    if kind == "open_url":
        return open_url(binding.get("target", ""), prefs.get("browser", "default"),
                        prefs.get("profile", ""))
    if kind == "open_app":
        return open_app(binding.get("target", ""))
    return False, "Nothing to open."
