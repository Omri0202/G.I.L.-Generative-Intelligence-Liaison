"""
mac/camera_window.py — "open your eyes" on a Mac (the Mac side of eyes.CameraWindow).

On Windows the camera window is a second OpenCV process with its own window. On a Mac the camera is the one the
gesture service already runs (mac/camera_worker.py), which writes a picture to a shared file every 0.4 seconds.
So the "window" here is that camera: opening it turns the camera on (for as long as nothing else asked for it),
the pictures come from the shared file, and closing it ends only what opening it started. The green camera light
on the Mac is the visible sign that G.I.L. is looking.
"""

from __future__ import annotations

import threading
import time

from logger import get as _get_log

log = _get_log("mac.camera_window")

FRESH_SECONDS = 2.0


def _frame_file():
    import eyes
    return eyes._FRAME_FILE


class CameraWindow:
    """Same methods as eyes.CameraWindow on Windows."""

    def __init__(self, on_close=None):
        self._on_close = on_close
        self._dead = False
        self._born_at = time.time()
        try:
            import gesture_service
            gesture_service.get().start(implicit=True)           # a camera that only the "eyes" asked for ends with them
        except Exception:
            log.warning("could not start the camera", exc_info=True)
        threading.Thread(target=self._watch, daemon=True, name="GIL-CamWatch").start()

    def _fresh(self) -> bool:
        try:
            return time.time() - _frame_file().stat().st_mtime < FRESH_SECONDS
        except OSError:
            return False

    def _finish(self) -> None:
        self._dead = True
        if self._on_close:
            try:
                self._on_close()
            except Exception:
                pass

    def _watch(self) -> None:
        for _ in range(60):                       # up to 12 s: the first start also waits for the camera permission box
            if self._fresh():
                break
            if self._dead:
                return
            time.sleep(0.2)
        else:
            log.info("the camera never delivered a picture")
            self._finish()
            return
        while not self._dead:
            time.sleep(0.5)
            if not self._fresh():
                break
        if not self._dead:
            self._finish()

    # ── what the rest of G.I.L. calls ─────────────────────────────────────────
    def get_current_frame(self) -> bytes | None:
        for _ in range(10):
            try:
                data = _frame_file().read_bytes()
                if len(data) > 1000:
                    return data
            except OSError:
                pass
            time.sleep(0.2)
        return None

    def set_status(self, text: str) -> None:
        pass

    def bring_to_front(self) -> bool:
        return self._fresh()                      # there is no separate window to raise: the camera is simply on

    def is_streaming(self) -> bool:
        return self._fresh()

    def is_alive(self) -> bool:
        if self._dead:
            return False
        return self._fresh() or time.time() - self._born_at < 12.0

    def close(self) -> None:
        self._dead = True
        try:
            import gesture_service
            gesture_service.get().camera_window_closed()          # stops the camera only if opening the window started it
        except Exception:
            pass
