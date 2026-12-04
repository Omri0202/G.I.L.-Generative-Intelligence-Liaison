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
