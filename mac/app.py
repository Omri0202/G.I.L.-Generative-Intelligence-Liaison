"""
mac/app.py — G.I.L. for Mac: the program the user opens.

One executable, three jobs, chosen by its first argument (a packaged app has no `python` to start
other scripts with, so it starts ITSELF again):

    (nothing)          the menu-bar app: ◈ in the menu bar — the guided setup, signing in, then all of G.I.L.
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
    def __init__(self, service, hub, opener, clipboard, report, logs_dir, quit_fn=lambda: None, session=None,
                 send_report=None, ask_note=None):
        self.svc, self.hub, self.open_page, self.clipboard = service, hub, opener, clipboard
        self.report, self.logs_dir, self._quit = report, logs_dir, quit_fn
        self.session = session
        self._send_report, self._ask_note = send_report, ask_note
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
        if snap.get("needs_permission"):
            return "Needs your OK: " + str(snap.get("message") or "allow the camera")[:80]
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

    def open_setup_guide(self) -> bool:
        return self.open_page("/setup")

    @staticmethod
    def menu_title(snap: dict, session=None) -> str:
        """The menu-bar text: ◈ for G.I.L. (what it is doing). ✋ is added only once the camera really sees pictures; while it is
        still starting it is ✋…, and ✋! when it needs the person (an error, or the camera not allowed yet)."""
        base = session.title() if session is not None else "◈"
        if snap.get("on"):
            if snap.get("phase") == "error" or snap.get("needs_permission"):
                base += " ✋!"
            elif snap.get("phase") == "ready":
                base += " ✋"
            else:
                base += " ✋…"
        return base

    # things the session does (each says what happened, for the notification)
    def open_chat(self) -> bool:
        if self.session is None or not self.session.open_chat():
            return self.open_setup_guide() if self.session is None else False
        return True

    def wake(self) -> bool:
        return bool(self.session and self.session.wake())

    def toggle_voice(self) -> str:
        return self.session.toggle_voice() if self.session else "G.I.L. isn't signed in yet."

    def sign_in(self) -> bool:
        return bool(self.session and self.session.start())

    def check_updates(self) -> str:
        return self.session.check_updates() if self.session else "Sign in first, then check for updates."

    def open_gesture_settings(self, first_time: bool = False) -> bool:
        return self.open_page("/?setup=1" if first_time else "/")

    def copy_report(self) -> bool:
        return self.clipboard(self.report())

    def send_problem_report(self) -> str:
        """The menu's “Send a problem report…”: ask what went wrong (optional), then make the file, copy it, show it in Finder and
        open the email. Returns what to tell the person ('' when they pressed Cancel)."""
        note = self._ask_note() if self._ask_note is not None else ""
        if note is None:
            return ""
        if self._send_report is None:
            return "Reports aren't available in this build."
        return str(self._send_report(note).get("message") or "")
    def show_logs(self) -> bool:
        return self.open_page(None, folder=self.logs_dir)

    def quit(self) -> None:
        if self.session is not None:
            try:
                self.session.shutdown()
            except Exception:
                pass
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


def _target_opener(open_page):
    """What G.I.L.'s window calls to open something: a page of its own ("/setup") or a folder on the Mac."""
    from . import proc

    def open_target(target) -> bool:
        target = str(target or "")
        if target.startswith("/"):
            return open_page(target)
        return proc.run([proc.OPEN, target], 8)[0] == 0
    return open_target


def _copy_to_clipboard(text: str) -> bool:
    from . import proc
    return proc.run([proc.PBCOPY], 5, input_text=text)[0] == 0


def write_output_to_log(name: str) -> bool:
    """The camera process has no terminal. What it prints — and what macOS, OpenCV and MediaPipe write to the error channel, and a
    hard crash's stack — goes to a file in the log folder, so the problem report can show it. Starts afresh when it gets big."""
    import faulthandler
    import time as _time
    try:
        from . import paths
        folder = os.environ.get("GIL_LOG_DIR") or str(paths.logs_dir())
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, name)
        if os.path.exists(target) and os.path.getsize(target) > 400_000:
            os.remove(target)
        handle = open(target, "a", buffering=1, encoding="utf-8", errors="replace")
        handle.write(f"\n--- camera process {_time.strftime('%Y-%m-%d %H:%M:%S')} (pid {os.getpid()}) ---\n")
        os.dup2(handle.fileno(), 1)
        os.dup2(handle.fileno(), 2)
        sys.stdout = sys.stderr = handle
        faulthandler.enable(handle)
        return True
    except Exception:
        return False


def install_dock_click(rumps, on_click, log) -> bool:
    """Clicking G.I.L.'s Dock icon (or opening it again from Finder) opens the chat — otherwise a click would do nothing, since the app
    is already running. Added to the menu-bar library's application delegate; False (and nothing changes) if that isn't possible."""
    try:
        import objc

        def click():
            try:
                on_click()
            except Exception:
                log.warning("opening the chat from the Dock icon failed", exc_info=True)

        def reopen(self, app, has_visible_windows):
            threading.Thread(target=click, daemon=True, name="GIL-DockClick").start()
            return True                              # handled: macOS does nothing more

        handler = objc.selector(reopen, selector=b"applicationShouldHandleReopen:hasVisibleWindows:",
                                signature=objc._C_NSBOOL + b"@:@" + objc._C_NSBOOL)
        objc.classAddMethods(rumps.rumps.NSApp, [handler])
        return True
    except Exception:
        log.debug("could not listen for clicks on the Dock icon", exc_info=True)
        return False


def install_error_logging(log) -> None:
    """An error nobody caught — in a background thread, or on the main one — goes to G.I.L.'s log file, so the report the person
    copies (and the log folder) shows it. Run from Finder, the app has no terminal: without this such an error vanishes."""
    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(args.thread, "name", "?")
        log.error("uncaught error in thread %s: %s: %s", name, getattr(args.exc_type, "__name__", "?"), args.exc_value,
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    def main_hook(exc_type, exc, tb):
        if not issubclass(exc_type, KeyboardInterrupt):
            log.error("uncaught error: %s: %s", exc_type.__name__, exc, exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    threading.excepthook = thread_hook
    sys.excepthook = main_hook


def run_menu_app(argv: list[str]) -> int:
    from . import native, paths
    from .helper import HELPER
    env = paths.setup_environment()
    if not single_instance(env["data"]):
        _fatal("G.I.L. is already running.\n\nLook for ◈ in the menu bar at the top of the screen.")
        return 0

    from logger import get as get_log
    log = get_log("mac.app")
    install_error_logging(log)
    log.info("G.I.L. for Mac starting (frozen=%s, argv=%s)", getattr(sys, "frozen", False), argv)

    rumps = native.get("rumps")
    if rumps is None:
        log.error("rumps is not available")
        _fatal("A part of the app (the menu-bar library) is missing.\nPlease send the self-check report to " + HELPER + ".")
        return 1

    from . import checks, desktop, overlay, secrets, session as session_mod, setup_flow
    secrets.apply_to_environ()                       # the Groq key etc. the person saved in the setup
    import gesture_hub
    import gesture_service

    svc = gesture_service.get()
    threading.Thread(target=gesture_hub.start_server, daemon=True, name="GIL-Hub").start()
    open_page = _page_opener(gesture_hub)
    from_login = "--login" in argv                   # the Mac opened us at login: stay in the menu bar, don't pop the chat up
    sess = session_mod.Session(opener=_target_opener(open_page), notifier=desktop.notify,
                               quit_fn=lambda: rumps.quit_application(), open_chat_at_start=not from_login)
    from . import report as report_mod
    ctl = Controller(svc, gesture_hub, open_page, _copy_to_clipboard, checks.report_text, paths.logs_dir(),
                     quit_fn=lambda: rumps.quit_application(), session=sess,
                     send_report=report_mod.send, ask_note=report_mod.ask_note)
    badge = overlay.Overlay(svc)
    smoke = float(os.environ.get("GIL_SMOKE_SECONDS", "0") or 0)
    run_in_thread = lambda fn, name: (lambda _=None: threading.Thread(target=fn, daemon=True, name=name).start())

    class MenuApp(rumps.App):
        def __init__(self):
            super().__init__("G.I.L.", title="◈ …", quit_button=None)
            self.status_item = rumps.MenuItem("Starting…")
            self.gesture_item = rumps.MenuItem("Gestures are off")
            self.voice_item = rumps.MenuItem("Silence G.I.L.'s voice", callback=run_in_thread(ctl.toggle_voice, "GIL-Voice"))
            self.toggle_item = rumps.MenuItem("Turn gestures on", callback=self.on_toggle)
            self.signin_item = rumps.MenuItem("Sign in…", callback=run_in_thread(ctl.sign_in, "GIL-SignIn"))
            self.menu = [
                self.status_item, None,
                rumps.MenuItem("Open the chat", callback=run_in_thread(ctl.open_chat, "GIL-Chat")),
                rumps.MenuItem("Wake G.I.L.  (Ctrl+Shift+G)", callback=run_in_thread(ctl.wake, "GIL-Wake")),
                self.voice_item, self.signin_item, None,
                self.gesture_item, self.toggle_item,
                rumps.MenuItem("Choose what each gesture does…", callback=run_in_thread(ctl.open_gesture_settings, "GIL-Gestures")),
                None,
                rumps.MenuItem("Setup guide…", callback=run_in_thread(ctl.open_setup_guide, "GIL-Setup")),
                rumps.MenuItem("Setup & self-check…", callback=run_in_thread(ctl.open_setup_check, "GIL-Check")),
                rumps.MenuItem("Check for updates…", callback=lambda _: threading.Thread(
                    target=lambda: desktop.notify("G.I.L.", ctl.check_updates()), daemon=True).start()),
                None,
                rumps.MenuItem("Send a problem report…", callback=lambda _: threading.Thread(
                    target=lambda: (lambda m: m and desktop.notify("G.I.L.", m))(ctl.send_problem_report()),
                    daemon=True, name="GIL-Report").start()),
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
                self.title = ctl.menu_title(snap, sess)
                self.status_item.title = sess.line()
                self.gesture_item.title = ctl.status_line(snap)
                self.toggle_item.title = ctl.toggle_label(snap)
                self.voice_item.title = "Silence G.I.L.'s voice" if sess.voice_is_on() else "Let G.I.L. speak again"
                self.signin_item.hidden = sess.state in (session_mod.RUNNING, session_mod.SIGNING_IN)
                badge.update(snap)
            except Exception:
                log.debug("menu tick failed", exc_info=True)
            if smoke and __import__("time").time() - self._started > smoke:
                log.info("smoke run finished")
                print("[G.I.L.] smoke ok", flush=True)         # (a pipe buffers; the app is about to quit)
                rumps.quit_application()

    install_dock_click(rumps, ctl.open_chat, log)
    app = MenuApp()
    if smoke:
        pass
    elif setup_flow.needs_setup():
        setup_flow.on_complete(sess.start)           # when the setup is finished, G.I.L. starts by itself
        threading.Timer(1.5, ctl.open_setup_guide).start()   # first time: walk the person through everything
    else:
        sess.start()
    app.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--camera-worker" in argv:
        from . import paths
        paths.setup_environment()
        if paths.is_frozen() and "--source" not in argv:
            write_output_to_log("camera.log")        # (no terminal here: what the camera process says would be lost; a test run
                                                     #  with --source wants its words on the screen, where the build reads them)
        from . import camera_worker
        return camera_worker.main(argv)
    if any(flag in argv for flag in ("--self-check", "--version", "--face-test", "--permissions-test", "--make-report")):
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
