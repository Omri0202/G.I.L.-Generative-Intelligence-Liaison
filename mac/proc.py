"""
mac/proc.py — run a macOS command safely.

Always an argument list (never a shell string), always with a timeout, always with the full
path: an app started from Finder has a bare PATH (/usr/bin:/bin:/usr/sbin:/sbin), so `osascript`
alone isn't always found. Tests patch `run` and never touch the real system.
"""

from __future__ import annotations

import subprocess

OSASCRIPT = "/usr/bin/osascript"
OPEN = "/usr/bin/open"
SCREENCAPTURE = "/usr/sbin/screencapture"
SYSCTL = "/usr/sbin/sysctl"
SW_VERS = "/usr/bin/sw_vers"
PMSET = "/usr/bin/pmset"
SAY = "/usr/bin/say"
PBCOPY = "/usr/bin/pbcopy"
SYSTEM_PROFILER = "/usr/sbin/system_profiler"


def run(cmd: list, timeout: float = 10.0, input_text: str | None = None) -> tuple[int, str, str]:
    """(return code, stdout, stderr). 127 = command missing, 124 = timed out, 126 = couldn't start."""
    try:
        r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout,
                           input=input_text)
        return r.returncode, r.stdout or "", r.stderr or ""
    except FileNotFoundError:
        return 127, "", f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]} timed out after {timeout:g}s"
    except OSError as exc:
        return 126, "", str(exc)


def osascript(script: str, timeout: float = 10.0) -> tuple[int, str, str]:
    """Run one line of AppleScript."""
    return run([OSASCRIPT, "-e", script], timeout)


def spawn(cmd: list) -> bool:
    """Start something and don't wait for it (a browser, an app). True if it started."""
    try:
        subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        return True
    except OSError:
        return False
