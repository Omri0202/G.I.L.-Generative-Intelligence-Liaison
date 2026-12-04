"""
mac/voice_out.py — G.I.L.'s voice on a Mac (the Mac side of voice.py).

  * a spoken sentence arrives as an .mp3 from the free online voice (edge-tts) or ElevenLabs and is played
    with `afplay`, which comes with every Mac; it is checked every 50 ms so "stop" cuts it off at once;
  * with no internet (or if that voice fails) the Mac's own voice, `say`, speaks it instead.

Only argument lists are used, never a shell string, and the text is passed after `--` so a sentence that
starts with a dash can never be read as an option.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time

from . import proc

AFPLAY = "/usr/bin/afplay"
_HEBREW = re.compile(r"[֐-׿]")

_current: subprocess.Popen | None = None
_lock = threading.Lock()


def _run_interruptible(cmd: list, should_stop, timeout: float = 600.0) -> bool:
    """Start a sound-making command and wait for it; kill it the moment should_stop() says so. True if it ran."""
    global _current
    try:
        p = subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    with _lock:
        _current = p
    started = time.time()
    try:
        while p.poll() is None:
            if should_stop() or time.time() - started > timeout:
                p.terminate()
                try:
                    p.wait(2)
                except subprocess.TimeoutExpired:
                    p.kill()
                break
            time.sleep(0.05)
        return True
    finally:
        with _lock:
            if _current is p:
                _current = None


def play_file(path: str, should_stop=lambda: False) -> bool:
    """Play a sound file (mp3, wav, aiff…) to the end, or until should_stop() is true."""
    if should_stop():
        return True
    return _run_interruptible([AFPLAY, path], should_stop)


def say(text: str, should_stop=lambda: False) -> bool:
    """Speak with the Mac's own voice (Hebrew uses Carmit when it is installed)."""
    text = (text or "").strip()[:2000]
    if not text:
        return True
    cmd = [proc.SAY]
    if _HEBREW.search(text):
        cmd += ["-v", "Carmit"]
    cmd += ["--", text]
    return _run_interruptible(cmd, should_stop)


def stop() -> None:
    """Cut off whatever is being said right now."""
    with _lock:
        p = _current
    if p is not None and p.poll() is None:
        try:
            p.terminate()
        except OSError:
            pass


def voices() -> list[str]:
    """Names of the voices this Mac can speak with (for the setup check)."""
    rc, out, _ = proc.run([proc.SAY, "-v", "?"], 8)
    return [ln.split()[0] for ln in out.splitlines() if ln.strip()] if rc == 0 else []
