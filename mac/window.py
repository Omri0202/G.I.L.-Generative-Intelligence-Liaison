"""
mac/window.py — open the setup page as its own little app window.

Chrome (or Edge, or Brave) can show a page with no address bar or tabs (`--app=`), which makes
the setup page look like part of G.I.L. If none of those is installed it opens in the user's
normal browser (Safari…). The window uses its own throw-away browser profile, so it never mixes with
the user's tabs or logins.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import links, proc

_APP_BROWSERS = ("chrome", "edge", "brave")
_last_app: list[str] = []


def _profile_dir() -> Path:
    import gesture_catalog
    return gesture_catalog.DATA_DIR / "_gesture_profile"


def launch_app_window(address: str) -> bool:
    """Show `address` as an app window. True if something was opened."""
    for bid in _APP_BROWSERS:
        if links.app_path(bid) is None:
            continue
        spec = links.BROWSERS[bid]
        rc, _, _ = proc.run([proc.OPEN, "-na", spec["app"], "--args", f"--app={address}",
                             "--window-size=1100,800", f"--user-data-dir={_profile_dir()}",
                             "--no-first-run", "--no-default-browser-check", "--disable-extensions"], 10)
        if rc == 0:
            _last_app[:] = [spec["app"]]
            return True
    rc, _, _ = proc.run([proc.OPEN, address], 10)          # the default browser: Safari, if nothing else
    _last_app[:] = []
    return rc == 0


def is_open() -> bool:
    """A page is connected to the hub right now (it keeps a live connection while open)."""
    try:
        import gesture_hub
        return bool(gesture_hub._clients)
    except Exception:
        return False


def raise_window() -> bool:
    """Bring the browser that shows the page to the front."""
    if not _last_app:
        return False
    rc, _, _ = proc.run([proc.OPEN, "-a", _last_app[0]], 8)
    return rc == 0


# ── a window we can close again ───────────────────────────────────────────────

#: the program inside each Chromium browser's .app
_BINARIES = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave Browser"}


def chromium_binary() -> Path | None:
    """The executable of the first installed Chrome / Edge / Brave, or None."""
    for bid in _APP_BROWSERS:
        app = links.app_path(bid)
        if app is None:
            continue
        exe = app / "Contents" / "MacOS" / _BINARIES[bid]
        if exe.is_file():
            return exe
    return None


def launch_window(url: str, profile: Path | str, fullscreen: bool = False,
                  size: tuple[int, int] = (1180, 860)) -> subprocess.Popen | None:
    """Show `url` as a chromeless app window in its OWN browser process (its own throw-away profile), so the
    caller keeps a handle it can close. Returns None if no Chromium browser is installed."""
    exe = chromium_binary()
    if exe is None:
        return None
    args = [str(exe), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions"]
    args += ["--start-fullscreen"] if fullscreen else [f"--window-size={size[0]},{size[1]}"]
    try:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True)
    except OSError:
        return None


def open_in_default_browser(url: str) -> bool:
    return proc.run([proc.OPEN, url], 10)[0] == 0


def close_window(handle: subprocess.Popen | None) -> None:
    """Close a window opened by launch_window()."""
    if handle is None or handle.poll() is not None:
        return
    try:
        handle.terminate()
        handle.wait(timeout=3)
    except Exception:
        try:
            handle.kill()
        except Exception:
            pass
