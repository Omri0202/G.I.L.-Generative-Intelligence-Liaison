"""
mac/launchd.py — "Start G.I.L. when I log in" (the Mac side of the Windows startup registration).

A tiny file in ~/Library/LaunchAgents tells the Mac to open G.I.L. when this person logs in. It is written
and removed here, and macOS shows its own "G.I.L. can run in the background" note the first time — which is
the Mac being honest about it, not an error.

The app is started with `open`, exactly as if the person had double-clicked it, so the camera / microphone
permissions they already gave are the ones used. When G.I.L. is run from source (a developer), the same
agent starts `python -m mac` instead.
"""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path

from . import paths, proc

LABEL = "com.omri.gil.login"
#: tells G.I.L. it was opened by the Mac at login, so it stays in the menu bar instead of opening its chat
LOGIN_FLAG = "--login"
LAUNCHCTL = "/bin/launchctl"


def agents_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents"


def plist_path() -> Path:
    return agents_dir() / f"{LABEL}.plist"


def program_arguments() -> list[str]:
    """What the Mac should run at login."""
    bundle = paths.bundle_path()
    if bundle is not None:
        return [proc.OPEN, "-a", str(bundle), "--args", LOGIN_FLAG]
    return [sys.executable, "-m", "mac", LOGIN_FLAG]


def plist_data() -> dict:
    data = {
        "Label": LABEL,
        "ProgramArguments": program_arguments(),
        "RunAtLoad": True,
        "KeepAlive": False,                         # if the person quits G.I.L., it stays quit
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",           # only in a real login, never over SSH
    }
    if paths.bundle_path() is None:
        data["WorkingDirectory"] = str(paths.resources_dir())
    return data


def _domain() -> str:
    return f"gui/{os.getuid()}"


def is_enabled() -> bool:
    try:
        data = plistlib.loads(plist_path().read_bytes())
        return data.get("Label") == LABEL
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def enable() -> tuple[bool, str]:
    try:
        agents_dir().mkdir(parents=True, exist_ok=True)
        plist_path().write_bytes(plistlib.dumps(plist_data()))
    except OSError as exc:
        return False, f"I couldn't write the start-up file ({exc.strerror or exc})."
    # No `launchctl bootstrap` here: it would start a second G.I.L. right now. The Mac reads the file at the next login.
    return True, "G.I.L. will open by itself the next time you log in."


def disable() -> tuple[bool, str]:
    proc.run([LAUNCHCTL, "bootout", f"{_domain()}/{LABEL}"], 8)
    try:
        plist_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        return False, f"I couldn't remove the start-up file ({exc.strerror or exc})."
    return True, "G.I.L. will no longer open by itself."
