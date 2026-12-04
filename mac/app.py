"""
mac/app.py — G.I.L. for Mac: the program the user opens.

One executable, three jobs, chosen by its first argument (a packaged app has no `python` to start
other scripts with, so it starts ITSELF again):

    (nothing)          the menu-bar app: ✋ in the menu bar, the on-screen sign, the setup page
    --camera-worker    the camera process (mac/camera_worker.py)
    --self-check       print the self-check report and exit (mac/cli.py)

If anything goes wrong while starting, a normal macOS dialog says so and where the log is — the
app never just silently doesn't open.
"""

from __future__ import annotations

import os
import sys
import threading
import traceback

TITLE_OFF, TITLE_ON, TITLE_WAIT, TITLE_BAD = "✋ Off", "✋ On", "✋ …", "✋ !"


def _fatal(message: str) -> None:
    """A plain macOS dialog — used when the app can't even start its menu."""
    from . import paths, proc
    text = (message + f"\n\nThe log is in: {paths.logs_dir()}").replace("\\", "\\\\").replace('"', '\\"')
    proc.osascript(f'display dialog "{text[:900]}" with title "G.I.L." buttons {{"OK"}} default button 1 with icon stop', 120)


# ── what the menu does (no AppKit in here: tested on any computer) ─────────────

class Controller:
    def __init__(self, service, hub, opener, clipboard, report, logs_dir, quit_fn=lambda: None):
        self.svc, self.hub, self.open_page, self.clipboard = service, hub, opener, clipboard
        self.report, self.logs_dir, self._quit = report, logs_dir, quit_fn
        self._busy = threading.Lock()

    # titles
    @staticmethod
    def title_for(snap: dict) -> str:
        if not snap.get("on"):
            return TITLE_OFF
        phase = snap.get("phase")
        if phase == "error":
            return TITLE_BAD
        return TITLE_ON if phase == "ready" else TITLE_WAIT

    @staticmethod
    def status_line(snap: dict) -> str:
        if not snap.get("on"):
            return "Gestures are off"
        phase = snap.get("phase")
        if phase == "ready":
            return "Gestures are on — the camera is watching for your hand"
        if phase == "error":
            return "Needs attention: " + str(snap.get("message") or "see Setup")[:80]
        return str(snap.get("message") or "Starting the camera…")[:90]

    @staticmethod
    def toggle_label(snap: dict) -> str:
        return "Turn gestures off" if snap.get("on") else "Turn gestures on"

    # actions (each may take a moment, so the menu runs them off the main thread)
    def toggle(self) -> str:
        with self._busy:
            return self.svc.stop() if self.svc.is_on() else self.svc.start()

    def open_setup_check(self) -> bool:
        return self.open_page("/check")

    def open_gesture_settings(self, first_time: bool = False) -> bool:
        return self.open_page("/?setup=1" if first_time else "/")

    def copy_report(self) -> bool:
        return self.clipboard(self.report())

    def show_logs(self) -> bool:
        return self.open_page(None, folder=self.logs_dir)

    def quit(self) -> None:
        try:
            self.svc.stop()
        except Exception:
            pass
        try:
            self.hub.stop_server()
        except Exception:
            pass
        self._quit()


# ── one copy at a time ────────────────────────────────────────────────────────

_lock_file = None


def single_instance(support_dir) -> bool:
    """True if we are the only G.I.L. running (a lock file the system releases if we crash)."""
    global _lock_file
    import fcntl
    try:
        os.makedirs(support_dir, exist_ok=True)
        _lock_file = open(os.path.join(support_dir, "app.lock"), "w")
        fcntl.flock(_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_file.write(str(os.getpid()))
        _lock_file.flush()
        return True
    except OSError:
        return False


# ── pieces that need the real Mac ─────────────────────────────────────────────

def _page_opener(hub):
    from . import proc, window

    def open_page(route, folder=None) -> bool:
        if folder is not None:
            return proc.run([proc.OPEN, str(folder)], 8)[0] == 0
        port = hub.start_server()
        if not port:
            return False
        return window.launch_app_window(f"http://127.0.0.1:{port}{route}")
    return open_page


def _copy_to_clipboard(text: str) -> bool:
    from . import proc
    return proc.run([proc.PBCOPY], 5, input_text=text)[0] == 0


def run_menu_app(argv: list[str]) -> int:
    from . import native, paths
    env = paths.setup_environment()
    if not single_instance(env["data"]):
        _fatal("G.I.L. is already running.\n\nLook for ✋ in the menu bar at the top of the screen.")
        return 0

    from logger import get as get_log
    log = get_log("mac.app")
    log.info("G.I.L. for Mac starting (frozen=%s, argv=%s)", getattr(sys, "frozen", False), argv)

    rumps = native.get("rumps")
    if rumps is None:
        log.error("rumps is not available")
        _fatal("A part of the app (the menu-bar library) is missing.\nPlease send the self-check report to Omri.")
        return 1

    import gesture_catalog
    import gesture_hub
    import gesture_service
    from . import checks, overlay

    svc = gesture_service.get()
    threading.Thread(target=gesture_hub.start_server, daemon=True, name="GIL-Hub").start()
    ctl = Controller(svc, gesture_hub, _page_opener(gesture_hub), _copy_to_clipboard,
                     checks.report_text, paths.logs_dir(), quit_fn=lambda: rumps.quit_application())
    badge = overlay.Overlay(svc)
    smoke = float(os.environ.get("GIL_SMOKE_SECONDS", "0") or 0)

    class MenuApp(rumps.App):
        def __init__(self):
            super().__init__("G.I.L.", title=TITLE_OFF, quit_button=None)
            self.status_item = rumps.MenuItem("Gestures are off")
            self.toggle_item = rumps.MenuItem("Turn gestures on", callback=self.on_toggle)
            self.menu = [
                self.status_item, self.toggle_item, None,
                rumps.MenuItem("Setup & self-check…", callback=lambda _: threading.Thread(target=ctl.open_setup_check, daemon=True).start()),
                rumps.MenuItem("Choose what each gesture does…", callback=lambda _: threading.Thread(target=ctl.open_gesture_settings, daemon=True).start()),
                None,
                rumps.MenuItem("Copy report (to paste in a message)", callback=lambda _: ctl.copy_report()),
                rumps.MenuItem("Show the log folder", callback=lambda _: ctl.show_logs()),
                None,
                rumps.MenuItem("Quit G.I.L.", callback=lambda _: ctl.quit()),
            ]
            self._started = __import__("time").time()
            self._timer = rumps.Timer(self.tick, 0.3)
            self._timer.start()

        def on_toggle(self, _):
            threading.Thread(target=ctl.toggle, daemon=True, name="GIL-Toggle").start()

        def tick(self, _):
            try:
                snap = svc.snapshot()
                self.title = ctl.title_for(snap)
                self.status_item.title = ctl.status_line(snap)
                self.toggle_item.title = ctl.toggle_label(snap)
                badge.update(snap)
            except Exception:
                log.debug("menu tick failed", exc_info=True)
            if smoke and __import__("time").time() - self._started > smoke:
                log.info("smoke run finished")
                print("[G.I.L.] smoke ok")
                rumps.quit_application()

    app = MenuApp()
    prefs = gesture_catalog.prefs()
    if smoke:
        pass
    elif prefs.get("startup") == "on":
        threading.Thread(target=svc.start, daemon=True, name="GIL-AutoStart").start()
    if not smoke and not prefs.get("setup_done"):
        threading.Timer(1.5, ctl.open_setup_check).start()       # first time: show the person what to do
    app.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--camera-worker" in argv:
        from . import paths
        paths.setup_environment()
        from . import camera_worker
        return camera_worker.main(argv)
    if "--self-check" in argv or "--version" in argv:
        from . import cli
        return cli.main(argv)
    try:
        return run_menu_app(argv)
    except SystemExit:
        raise
    except BaseException as exc:                      # never fail silently
        tb = traceback.format_exc()
        try:
            from . import paths
            paths.setup_environment()
            with open(os.path.join(paths.logs_dir(), "crash.txt"), "a", encoding="utf-8") as fh:
                fh.write(tb + "\n")
        except Exception:
            pass
        try:
            _fatal(f"G.I.L. couldn't start:\n{type(exc).__name__}: {exc}")
        except Exception:
            pass
        print(tb, file=sys.stderr)
        return 1
