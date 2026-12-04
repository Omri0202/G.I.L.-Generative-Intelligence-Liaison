"""
mac/shell.py — the "window" the rest of G.I.L. talks to, on a Mac.

On Windows G.I.L.'s face is a Tk window (gui.GILWindow, 4,500 lines): an orb, a speech bubble, a floating chat
button, and it owns the chat. Everything else — the conversation engine, the coding agent, Vigil, the updater —
calls a small set of its methods: set_state(), add_chat_message(), after(), show_window()…

A Mac has no Tk to spare (it fights menu-bar apps for the main thread), and G.I.L.'s chat is already a web page
served by chat_web.WebChat. So on a Mac the "window" is this small class that offers the same methods and does the
Mac thing for each:

    set_state(...)          the menu-bar title and the "what G.I.L. is doing" line
    add_chat_message(...)   into the web chat (or the history, if the chat is closed)
    after(ms, fn)           run later, in order, on one background thread (there is no Tk event loop)
    show_window()           open the chat
    set_working / tool_block / request_approval / stream_thought …  forwarded to the web chat

Anything else the web chat can do is forwarded automatically (see __getattr__): the Windows window had to list
every such method by hand, and a forgotten one silently did nothing.
"""

from __future__ import annotations

import queue
import threading
import time

from logger import get as _get_log

log = _get_log("mac.shell")

#: what the menu bar shows for each state of the conversation engine
STATE_TITLES = {"idle": "◈", "listening": "◈", "thinking": "◈ …", "speaking": "◈ ♪", "working": "◈ ⚙",
                "muted": "◈ ⏸", "error": "◈ !"}
STATE_LINES = {"idle": "Ready", "listening": "Listening — say “Hey G.I.L.” or press Ctrl+Shift+G",
               "thinking": "Thinking…", "speaking": "Speaking", "working": "Working on it…",
               "muted": "Voice is muted", "error": "Needs attention"}


class _UiThread:
    """Runs callbacks one at a time, in the order they were scheduled, with optional delays (Tk's `after`)."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._alive = True
        self._t = threading.Thread(target=self._run, daemon=True, name="GIL-Ui")
        self._t.start()

    def submit(self, fn, delay: float = 0.0) -> None:
        if delay <= 0:
            self._q.put(fn)
        else:
            t = threading.Timer(delay, lambda: self._q.put(fn))
            t.daemon = True
            t.start()

    def _run(self) -> None:
        while self._alive:
            fn = self._q.get()
            if fn is None:
                break
            try:
                fn()
            except Exception:
                log.warning("a scheduled call failed", exc_info=True)

    def stop(self) -> None:
        self._alive = False
        self._q.put(None)


class MacWindow:
    """Same methods as gui.GILWindow, for a Mac."""

    #: set by main wiring: vigil_chat.gil_event, so the phone hears what G.I.L. says
    gil_event = None

    def __init__(self, username: str, opener=None, notifier=None, quit_fn=lambda: None):
        self.username = username
        self._ui = _UiThread()
        self._open_page = opener                      # opener(url) → bool, for project folders etc.
        self._notify = notifier or (lambda title, text: None)
        self._quit = quit_fn
        self._chat_win = None
        self._chat_lock = threading.Lock()
        self._on_activate = None
        self._state = "idle"
        self._said = ""
        self._heard = ""
        self._state_listeners: list = []
        self._closed = threading.Event()
        # set by the conversation engine
        self._engine = None
        self._chat_send_fn = None
        self._trim_history_fn = None

    # ── scheduling (Tk's `after`) ──────────────────────────────────────────────
    def after(self, ms, fn=None, *args):
        """after(ms, fn) — run fn on the UI thread after ms milliseconds. Returns None (nothing to cancel)."""
        if fn is None:                                 # after(ms) alone is a sleep in Tk; here it does nothing
            return None
        call = (lambda: fn(*args)) if args else fn
        self._ui.submit(call, max(0.0, float(ms or 0)) / 1000.0)
        return None

    def after_idle(self, fn, *args):
        return self.after(0, fn, *args)

    def after_cancel(self, _id) -> None:
        pass

    # ── state (the orb on Windows; the menu-bar title here) ────────────────────
    def set_state(self, state: str, heard: str | None = None, said: str | None = None) -> None:
        self._state = state or "idle"
        if heard is not None:
            self._heard = heard
        if said is not None:
            self._said = said
        for fn in list(self._state_listeners):
            try:
                fn(self._state)
            except Exception:
                pass

    @property
    def state(self) -> str:
        return self._state

    @property
    def last_said(self) -> str:
        return self._said

    def title(self) -> str:
        return STATE_TITLES.get(self._state, STATE_TITLES["idle"])

    def line(self) -> str:
        return STATE_LINES.get(self._state, self._state.capitalize())

    def on_state(self, fn) -> None:
        self._state_listeners.append(fn)

    # ── chat ──────────────────────────────────────────────────────────────────
    def _web_chat(self):
        win = self._chat_win
        try:
            return win if win is not None and win.winfo_exists() else None
        except Exception:
            return None

    def _open_chat_window(self) -> None:
        if not self._chat_send_fn:
            return
        with self._chat_lock:
            win = self._chat_win
            try:
                if win is not None and win.winfo_exists():
                    win.show()
                    return
            except Exception:
                pass
            try:
                from chat_web import WebChat
                self._chat_win = WebChat(self)
                try:
                    from chat_history import set_session_name_callback
                    set_session_name_callback(self._chat_win.session_named)
                except Exception:
                    pass
            except Exception:
                log.error("could not open the chat", exc_info=True)

    def show_window(self) -> None:
        self._open_chat_window()

    def _create_floating_chat_button(self) -> None:        # the menu-bar icon is the button on a Mac
        pass

    def add_chat_message(self, text: str, sender: str) -> None:
        """Into the chat if it is open, otherwise straight into the history (so nothing said is lost)."""
        self._gil_event("message", text, sender)

        def _do():
            win = self._web_chat()
            if win is not None:
                win.add_message(text, sender)
            else:
                try:
                    from chat_history import save_message
                    save_message(sender, text)
                except Exception:
                    pass
        self.after(0, _do)

    def _gil_event(self, *args) -> None:
        hook = self.gil_event
        if hook is not None:
            try:
                hook(*args)
            except Exception:
                pass

    def chat_show_typing(self) -> None:
        self.after(0, lambda: (self._web_chat() or _NOOP).show_typing())

    def chat_hide_typing(self) -> None:
        self.after(0, lambda: (self._web_chat() or _NOOP).hide_typing())

    def set_working(self, on: bool, label: str = "") -> None:
        win = self._web_chat()
        if win is not None:
            win.set_working(on)
        self.set_state("working" if on else "listening")
        self._gil_event("working", on, label)

    def send_rich_to_chat(self, kind: str, path) -> None:
        win = self._web_chat()
        if win is None:
            return
        try:
            if kind == "image":
                win.add_image_message(path)
            elif kind == "website":
                win.add_link_message(path)
        except Exception:
            pass

    def show_file_listing(self, path, listing: str) -> None:
        self.after(0, lambda: (self._web_chat() or _NOOP).add_file_listing(path, listing))

    def show_file_content(self, path, content: str) -> None:
        self.after(0, lambda: (self._web_chat() or _NOOP).add_file_content(path, content))

    def __getattr__(self, name: str):
        """Anything else the web chat offers (approval cards, tool blocks, thought streaming, usage gauges…)
        is passed straight to it. If the chat isn't open, or doesn't have it, it is an ordinary missing attribute —
        so callers that test with hasattr()/getattr() still behave."""
        if name.startswith("_"):
            raise AttributeError(name)
        win = self.__dict__.get("_chat_win")
        target = getattr(win, name, None) if win is not None else None
        if callable(target):
            return target
        raise AttributeError(name)

    # ── things that were their own Tk windows ──────────────────────────────────
    def show_proactive_suggestion(self, message: str) -> None:
        pass                                           # off on Windows too: too intrusive

    def show_update_toast(self, info: dict) -> None:
        notes = (info.get("notes") or "").strip()
        msg = (f"Update available: G.I.L. {info.get('version', '')}.\n" + (notes + "\n" if notes else "")
               + "Say “update yourself”, or open the menu-bar ◈ and choose “Check for updates”.")
        self.add_chat_message(msg, "gil")
        self._notify("G.I.L. update available", f"Version {info.get('version', '')} is ready to download.")

    def refresh_tasks(self) -> None:
        pass

    def open_project_view(self, project_name: str) -> None:
        from pathlib import Path
        folder = Path.home() / "Desktop" / (project_name or "")
        if self._open_page and folder.is_dir():
            self._open_page(str(folder))

    def show_3d(self, shape: str) -> None:
        self.add_chat_message("The 3D viewer isn't available in the Mac version yet.", "gil")

    def hide_3d(self) -> None:
        pass

    def show_webgen_progress(self) -> None:
        win = self._web_chat()
        if win is not None:
            win.set_working(True)

    def close_webgen_progress(self) -> None:
        win = self._web_chat()
        if win is not None:
            win.set_working(False)

    def open_settings(self) -> None:
        if self._open_page:
            self._open_page("/setup")

    def open_visual_inspector(self) -> None:
        pass

    # ── life cycle ─────────────────────────────────────────────────────────────
    def register_activate_callback(self, fn) -> None:
        self._on_activate = fn

    def activate(self) -> None:
        """The “wake G.I.L.” button in the menu."""
        if self._on_activate:
            threading.Thread(target=self._on_activate, daemon=True, name="GIL-ManualActivate").start()

    def mainloop(self) -> None:
        """Block until G.I.L. is closed (the real main loop of the Mac app belongs to its menu bar)."""
        self._closed.wait()

    def withdraw(self) -> None:
        pass

    def deiconify(self) -> None:
        self._open_chat_window()

    def close(self) -> None:
        self._do_quit()

    def _do_quit(self) -> None:
        self._closed.set()
        try:
            self._ui.stop()
        except Exception:
            pass
        self._quit()


class _Noop:
    def __getattr__(self, _name):
        return lambda *a, **k: None


_NOOP = _Noop()
