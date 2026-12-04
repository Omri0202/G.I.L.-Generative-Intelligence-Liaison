"""
spatial.py — start/stop G.I.L.'s Spatial Control.

The overlay runs as its own process: it needs a tkinter main loop, and GIL's GUI
already owns one in this process. Keeping it separate also means a crash in the
tracker can never take GIL down with it.
"""

from __future__ import annotations
from gilplat import data_dir as _gil_data, IS_MAC

import subprocess
import sys
from pathlib import Path

from logger import get as _get_log

log = _get_log("spatial")

ROOT = Path(__file__).parent
SCRIPT = ROOT / "spatial_overlay.py"
WORKSPACE = ROOT / "spatial_workspace.py"
MODEL = _gil_data() / "hand_landmarker.task"
TUTORIAL_FLAG = _gil_data() / "spatial_tutorial_done"

_proc: subprocess.Popen | None = None


# On a Mac the floating-windows workspace is not available (it moves Windows windows around).
# What a Mac does have is the hand camera — the same hand gestures, run by the menu-bar app —
# so /hands turns that on and off, and the workspace commands say plainly what is different.
MAC_NO_WORKSPACE = ("The floating **Spatial Workspace** only exists on Windows for now. "
                    "On this Mac you have hand gestures instead: say `/hands` to turn the hand camera "
                    "on or off, and use **Choose what each gesture does…** in the ◈ menu to pick "
                    "what each hand sign does.")


def _mac_gestures():
    import gesture_service
    return gesture_service.get()


def is_running() -> bool:
    if IS_MAC:
        try:
            return bool(_mac_gestures().is_on())
        except Exception:
            return False
    return _proc is not None and _proc.poll() is None


def first_time() -> bool:
    return not TUTORIAL_FLAG.exists()


def start() -> tuple[bool, str]:
    """Launch the overlay. Returns (ok, message for the user)."""
    global _proc
    if IS_MAC:
        try:
            text = _mac_gestures().start()
        except Exception as exc:
            log.error("hand camera start failed", exc_info=True)
            return False, f"I couldn't turn the hand camera on: {exc}"
        return True, "**Hand gestures on.** ✋ " + str(text or "")
    if is_running():
        return True, "Spatial control is already on."
    if not SCRIPT.is_file():
        return False, "The spatial overlay is missing from this install."
    if not MODEL.is_file():
        return False, ("The hand-tracking model isn't installed "
                       "(data/hand_landmarker.task).")
    try:
        # pythonw where available so no console window flashes up
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            pyw = Path(exe).with_name("pythonw.exe")
            if pyw.is_file():
                exe = str(pyw)
        _proc = subprocess.Popen(
            [exe, str(SCRIPT)], cwd=str(ROOT),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        log.error("spatial start failed", exc_info=True)
        return False, f"I couldn't start spatial control: {exc}"

    if first_time():
        return True, ("**Spatial control on.** ✋\n\nHold your hand up to the "
                      "camera — I'll walk you through it once, then get out of "
                      "the way.")
    return True, ("**Spatial control on.** ✋ Pinch to select, fist to grab a "
                  "window, two fists to zoom. `Esc` or `/spatial off` to stop.")


def stop() -> tuple[bool, str]:
    global _proc
    if IS_MAC:
        try:
            text = _mac_gestures().stop()
        except Exception as exc:
            log.error("hand camera stop failed", exc_info=True)
            return False, f"I couldn't turn the hand camera off: {exc}"
        return True, "**Hand gestures off.** The camera is released. " + str(text or "")
    if not is_running():
        return True, "Spatial control is already off."
    try:
        subprocess.run(["taskkill", "/PID", str(_proc.pid), "/T", "/F"],
                       capture_output=True, timeout=5,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        try:
            _proc.terminate()
        except Exception:
            pass
    _proc = None
    return True, "**Spatial control off.** The camera is released."


def toggle() -> tuple[bool, str]:
    return stop() if is_running() else start()


_ws: subprocess.Popen | None = None


def workspace_running() -> bool:
    return _ws is not None and _ws.poll() is None


def open_workspace(hands: bool = True) -> tuple[bool, str]:
    """Lift the open windows into the Spatial Workspace."""
    global _ws
    if IS_MAC:
        return False, MAC_NO_WORKSPACE
    if workspace_running():
        return True, "The workspace is already open."
    if not WORKSPACE.is_file():
        return False, "The spatial workspace is missing from this install."
    try:
        args = [sys.executable, str(WORKSPACE)]
        if not hands:
            args.append("--nohands")
        _ws = subprocess.Popen(args, cwd=str(ROOT))
    except Exception as exc:
        log.error("workspace start failed", exc_info=True)
        return False, f"I couldn't open the workspace: {exc}"
    return True, ("**Spatial Workspace.** 🪐 Your windows are floating — "
                  "fist to carry one, pinch to drop into it, `Esc` to come back.")


def scan_hands() -> tuple[bool, str]:
    """Learn the user's skin tone so the rendered hands are theirs."""
    if IS_MAC:
        return False, MAC_NO_WORKSPACE
    script = ROOT / "spatial_scan.py"
    if not script.is_file():
        return False, "The hand scanner is missing from this install."
    try:
        subprocess.Popen([sys.executable, str(script)], cwd=str(ROOT))
    except Exception as exc:
        return False, f"I couldn't start the hand scan: {exc}"
    return True, ("**Scanning your hands.** ✋ Hold an open hand up to the "
                  "camera and turn it slowly — I'll match the hands I draw to "
                  "your own.")


def close_workspace() -> tuple[bool, str]:
    global _ws
    if IS_MAC:
        return True, "There is no floating workspace on a Mac, so there is nothing to close."
    if not workspace_running():
        return True, "The workspace isn't open."
    try:
        subprocess.run(["taskkill", "/PID", str(_ws.pid), "/T", "/F"],
                       capture_output=True, timeout=5,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        try:
            _ws.terminate()
        except Exception:
            pass
    _ws = None
    return True, "Workspace closed."


def reset_tutorial() -> None:
    """Show the walkthrough again next time."""
    try:
        TUTORIAL_FLAG.unlink(missing_ok=True)
    except Exception:
        pass
