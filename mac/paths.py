"""
mac/paths.py — where G.I.L. keeps things on a Mac.

  ~/Library/Application Support/GIL/   settings, gesture choices, caches (GIL_DATA_DIR)
  ~/Library/Logs/GIL/                  the log file (GIL_LOG_DIR) — the thing to send if something breaks
  <GIL.app>/Contents/…                  the code and its pages/icons/hand model (read-only: never written to)

`setup_environment()` must run before any other G.I.L. module is imported, because they read
GIL_DATA_DIR / GIL_LOG_DIR when they load.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "GIL"             # the app bundle is GIL.app; this is also the folder name under Library
MODEL_NAME = "hand_landmarker.task"


def home() -> Path:
    return Path(os.path.expanduser("~"))


def support_dir() -> Path:
    return home() / "Library" / "Application Support" / APP_NAME


def logs_dir() -> Path:
    return home() / "Library" / "Logs" / APP_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resources_dir() -> Path:
    """The code and bundled files: PyInstaller's unpack folder in the app, the repo when run from source."""
    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def bundle_path() -> Path | None:
    """The .app this is running from (…/G.I.L.app), or None when run from source."""
    if not is_frozen():
        return None
    for parent in Path(sys.executable).resolve().parents:
        if parent.suffix == ".app":
            return parent
    return None


def model_candidates() -> list[Path]:
    """Where the hand model may be, best first: an explicit override, the app's own copy, the downloaded copy."""
    out = []
    env = os.environ.get("GIL_MODEL_FILE", "").strip()
    if env:
        out.append(Path(env))
    out.append(resources_dir() / "data" / MODEL_NAME)
    out.append(Path(os.environ.get("GIL_DATA_DIR") or support_dir()) / MODEL_NAME)
    return out


def find_model() -> Path | None:
    for p in model_candidates():
        try:
            if p.is_file() and p.stat().st_size > 1_000_000:
                return p
        except OSError:
            continue
    return None


def setup_environment() -> dict:
    """Point G.I.L. at the Mac folders (unless already pointed elsewhere) and create them."""
    os.environ.setdefault("GIL_DATA_DIR", str(support_dir()))
    os.environ.setdefault("GIL_LOG_DIR", str(logs_dir()))
    for d in (os.environ["GIL_DATA_DIR"], os.environ["GIL_LOG_DIR"]):
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return {"data": os.environ["GIL_DATA_DIR"], "logs": os.environ["GIL_LOG_DIR"]}
