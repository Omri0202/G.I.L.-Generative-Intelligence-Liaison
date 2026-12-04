"""
mac/sysinfo.py — what Mac is this? (for the self-check report and for choosing what to say)

Everything goes through `proc.run` / `platform`, so tests can describe any Mac they like.
"""

from __future__ import annotations

import importlib
import platform
import sys

from . import proc

_NAMES = {10: "Catalina or older", 11: "Big Sur", 12: "Monterey", 13: "Ventura",
          14: "Sonoma", 15: "Sequoia", 26: "Tahoe"}

#: The oldest macOS the app runs on (the bundled MediaPipe/OpenCV need 11).
MIN_MACOS = 11


def macos_version() -> str:
    """'14.5', or '' when this isn't a Mac."""
    return platform.mac_ver()[0] or ""


def major(version: str | None = None) -> int:
    v = version if version is not None else macos_version()
    try:
        first = int(str(v).split(".")[0])
    except ValueError:
        return 0
    if first == 10:                         # "10.16" is how an old Python sees Big Sur
        try:
            return 11 if int(str(v).split(".")[1]) >= 16 else 10
        except (IndexError, ValueError):
            return 10
    return first


def macos_name(version: str | None = None) -> str:
    return _NAMES.get(major(version), "")


def uses_system_settings(version: str | None = None) -> bool:
    """macOS 13 and later call it 'System Settings'; earlier it was 'System Preferences'."""
    return major(version) >= 13


def machine() -> str:
    """'arm64' (Apple Silicon) or 'x86_64' (Intel)."""
    return platform.machine() or ""


def _sysctl(name: str) -> str:
    rc, out, _ = proc.run([proc.SYSCTL, "-n", name], timeout=5)
    return out.strip() if rc == 0 else ""


def translated() -> bool:
    """True when an Intel build is running on an Apple Silicon Mac through Rosetta."""
    return _sysctl("sysctl.proc_translated") == "1"


def real_cpu_is_arm() -> bool:
    """Whether the hardware is Apple Silicon, whichever build is running."""
    return machine() == "arm64" or _sysctl("hw.optional.arm64") == "1"


def chip() -> str:
    """'Apple M2', 'Intel(R) Core(TM) i5-…' — what the Mac says it is."""
    return _sysctl("machdep.cpu.brand_string")


def model() -> str:
    """'MacBookAir10,1'."""
    return _sysctl("hw.model")


def memory_gb() -> int:
    try:
        return round(int(_sysctl("hw.memsize")) / (1024 ** 3))
    except ValueError:
        return 0


def app_arch_matches_mac() -> str:
    """'' when the build suits this Mac, else a plain-words warning."""
    if translated():
        return ("This is the Intel version running on an Apple Silicon Mac (through Rosetta). "
                "It works, but the Apple Silicon version is faster.")
    return ""


_LIBS = (("cv2", "opencv-python-headless"), ("mediapipe", "mediapipe"), ("numpy", "numpy"),
         ("PIL", "Pillow"), ("objc", "pyobjc-core"), ("Quartz", "pyobjc-framework-Quartz"),
         ("AVFoundation", "pyobjc-framework-AVFoundation"), ("rumps", "rumps"))


def library_versions() -> dict:
    """{'mediapipe': '0.10.21', 'cv2': 'NOT INSTALLED', …} — what the app was built with."""
    out = {}
    for mod, dist in _LIBS:
        ver = ""
        try:
            from importlib import metadata
            ver = metadata.version(dist)
        except Exception:
            try:
                ver = str(getattr(importlib.import_module(mod), "__version__", "") or "")
            except Exception:
                ver = ""
        out[dist] = ver or "NOT INSTALLED"
    return out


def snapshot() -> dict:
    ver = macos_version()
    return {
        "macos": ver, "macos_name": macos_name(ver), "arch": machine(), "chip": chip(),
        "model": model(), "memory_gb": memory_gb(), "rosetta": translated(),
        "python": sys.version.split()[0], "frozen": bool(getattr(sys, "frozen", False)),
        "libs": library_versions(),
    }
