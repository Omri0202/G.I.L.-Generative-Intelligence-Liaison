"""
mac/backend.py — the Mac side of everything the shared gesture code asks of its platform.

gestures.py, gesture_service.py, gesture_links.py and gesture_hub.py call these through
gesture_platform.backend(); on Windows that is None and they run their own code.
"""

from __future__ import annotations

import importlib.util
import os
import sys

from . import links, native, paths, permissions, pointer, proc, system


class MacBackend:
    name = "mac"

    # ── the screen and the pointer ────────────────────────────────────────────
    def screen_size(self) -> tuple[int, int]:
        return pointer.screen_size()

    def pointer(self) -> pointer.MacPointer:
        return pointer.MacPointer()

    # ── quick actions ─────────────────────────────────────────────────────────
    def run_quick(self, action: str):
        """(ok, message) for an action this Mac does, None for one it doesn't know."""
        return system.run_quick(action)

    def lock_screen(self):
        return system.lock_screen()

    def max_volume(self):
        return system.set_volume(100)

    def show_desktop(self):
        return system.show_desktop()

    # ── links and apps ────────────────────────────────────────────────────────
    def installed_browsers(self):
        return links.installed_browsers()

    def default_browser(self):
        return links.default_browser()

    def describe(self, browser, profile):
        return links.describe(browser, profile)

    def google_account(self, browser, profile):
        return links.google_account(browser, profile)

    def open_url(self, url, browser="default", profile=""):
        return links.open_url(url, browser, profile)

    def open_app(self, target):
        return links.open_app(target)

    def open_binding(self, binding, prefs):
        return links.open_binding(binding, prefs)

    # ── the camera process ────────────────────────────────────────────────────
    def viewer_command(self, parent_pid: int) -> list[str]:
        """How to start the camera process. A packaged app starts itself again; from source, `python -m mac`."""
        tail = ["--camera-worker", "--parent", str(parent_pid)]
        fake = os.environ.get("GIL_FAKE_CAMERA", "").strip()        # for build-machine tests: a picture/video instead of a camera
        if fake:
            tail += ["--source", fake]
        if getattr(sys, "frozen", False):
            return [sys.executable] + tail
        return [sys.executable, "-m", "mac"] + tail

    def before_launch(self) -> None:
        """Run inside the app itself just before the camera process starts. macOS shows its camera question for the app that asks
        from a proper window-owning process — the helper camera process has no window and no run loop, so its own question can fail
        to appear (or to list the app in Settings). Asked here, the helper finds the answer waiting."""
        from . import permissions
        if permissions.camera_status() == permissions.NOT_ASKED:
            permissions.request_camera()

    def viewer_cwd(self) -> str | None:
        return None if getattr(sys, "frozen", False) else str(paths.resources_dir())

    def cannot_run(self) -> str:
        """'' when gestures can run here, else what to tell the user."""
        if getattr(sys, "frozen", False):
            return ""
        missing = [m for m in ("cv2", "mediapipe") if importlib.util.find_spec(m) is None]
        if missing:
            return ("Gesture detection needs " + " and ".join(missing) +
                    " — install with: bash mac/install-deps.sh (it runs pip install -r mac/requirements-mac.txt, then installs MediaPipe)")
        return ""

    def has_camera(self) -> bool:
        """False only when macOS positively lists no camera."""
        av = native.get("AVFoundation")
        if av is None:
            return True
        try:
            return len(av.AVCaptureDevice.devicesWithMediaType_(av.AVMediaTypeVideo)) > 0
        except Exception:
            return True

    # ── the setup window ──────────────────────────────────────────────────────
    def launch_window(self, address: str) -> bool:
        from . import window
        return window.launch_app_window(address)

    def window_open(self) -> bool:
        from . import window
        return window.is_open()

    def raise_window(self) -> bool:
        from . import window
        return window.raise_window()

    # ── extras the hub page can call ──────────────────────────────────────────
    def hub_api(self) -> dict:
        from . import checks, setup_flow
        return {**checks.api(), **setup_flow.api()}

    def hub_pages(self) -> dict:
        from . import checks, setup_flow
        return {**checks.pages(), **setup_flow.pages()}
