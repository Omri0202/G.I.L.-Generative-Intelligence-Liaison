"""
gilplat.py — Project G.I.L.

Which operating system G.I.L. is running on, and where its files live.

Windows is G.I.L.'s home: every Windows code path is the original one and is
only skipped when `IS_MAC` is true. The Mac side lives in the `mac/` package.

Files:
  * ROOT        — the code and the bundled pages/icons/models. Inside the Mac app
                  that folder is read-only, so nothing is ever written there.
  * data_dir()  — what G.I.L. writes (settings, the log, caches). Windows: the
                  `data/` folder next to the code, exactly as before. Mac: the
                  user's Application Support folder (the Mac app sets GIL_DATA_DIR).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
FROZEN = bool(getattr(sys, "frozen", False))

#: The code and its bundled resources (web pages, icons, the hand model).
ROOT = Path(__file__).resolve().parent


def data_dir() -> Path:
    """Where G.I.L. keeps what it writes. GIL_DATA_DIR wins; otherwise `data/` beside the code."""
    env = os.environ.get("GIL_DATA_DIR", "").strip()
    return Path(env) if env else ROOT / "data"


def log_dir() -> Path:
    """Where the log goes. GIL_LOG_DIR wins; otherwise the data folder."""
    env = os.environ.get("GIL_LOG_DIR", "").strip()
    return Path(env) if env else data_dir()


def db_dir() -> Path:
    """Where the sign-in database lives. Windows: `database/` beside the code, as always. Mac: inside the data folder."""
    env = os.environ.get("GIL_DATA_DIR", "").strip()
    return Path(env) / "database" if env else ROOT / "database"


def user_name() -> str:
    """The first name of the person using G.I.L.: whoever signed in (GIL_USER), else the profile, else a default.

    Windows is the owner's own copy and keeps saying their name, exactly as before; a Mac never assumes anybody."""
    if not IS_MAC:
        return "Omri"
    env = os.environ.get("GIL_USER", "").strip()
    if env:
        return env
    try:
        import json
        data = json.loads((data_dir() / "user_profile.json").read_text(encoding="utf-8"))
        name = str(data.get("address_as") or data.get("name") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return "there" if IS_MAC else "Omri"


def grab_screen(bbox=None):
    """A picture (PIL image) of the screen, or of `bbox` = (left, top, right, bottom). Windows: PIL's ImageGrab, as always."""
    if IS_MAC:
        from mac import desktop
        return desktop.grab(bbox)
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab()


def shell_argv(command: str) -> list:
    """The argument list that runs one shell command line: PowerShell on Windows (as always), a zsh login shell on a Mac
    (a login shell, so the person's own PATH — Homebrew, Python — is there, which a Dock-launched app doesn't have)."""
    if IS_MAC:
        return ["/bin/zsh", "-lc", command]
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]


def open_path(path) -> bool:
    """Open a file or folder with whatever the computer uses for it: os.startfile on Windows (as always), `open` on a Mac."""
    if IS_MAC:
        from mac import desktop
        return desktop.open_path(str(path))
    import os
    try:
        os.startfile(str(path))
        return True
    except OSError:
        return False
