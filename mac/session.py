"""
mac/session.py — signing in, and starting everything G.I.L. does once you are in. (main.py's job on Windows.)

Order, exactly as on Windows, but with Mac parts:

    1. who are you?    a sign-in from the last few minutes → your face → the password page → a plain macOS password box
    2. start G.I.L.    chat history, context/goal/proactive engines, the “window” (mac/shell.py), the conversation
                       engine (voice, wake phrase, hotkeys, gestures), Gmail/WhatsApp recaps, Vigil, the update check
    3. on the way out  save the session, say goodbye

Every optional service starts inside its own try/except: one that can't start on this Mac is logged and skipped,
it never stops G.I.L. from opening. The menu-bar app (mac/app.py) owns the main loop; this runs on background threads.
"""

from __future__ import annotations

import os
import threading
import time

from logger import get as _get_log

from . import accounts, proc, setup_flow

log = _get_log("mac.session")

IDLE, SIGNING_IN, RUNNING, SIGNED_OUT, FAILED = "idle", "signing_in", "running", "signed_out", "failed"


class Session:
    def __init__(self, opener=lambda target: False, notifier=lambda title, text: None, quit_fn=lambda: None,
                 open_chat_at_start: bool = True):
        self._open = opener
        self._notify = notifier
        self._quit = quit_fn
        self.open_chat_at_start = open_chat_at_start
        self.state = IDLE
        self.error = ""
        self.username: str | None = None
        self.window = None
        self.engine = None
        self._lock = threading.Lock()
        self._shut = False

    # ── sign in ────────────────────────────────────────────────────────────────
    def start(self) -> bool:
        """Sign in and start everything, on a background thread. False if that is already happening or done."""
        with self._lock:
            if self.state in (SIGNING_IN, RUNNING):
                return False
            self.state = SIGNING_IN
        threading.Thread(target=self.begin, daemon=True, name="GIL-Session").start()
        return True

    def begin(self) -> bool:
        with self._lock:
            self.state = SIGNING_IN
        try:
            who = self.sign_in()
        except Exception as exc:
            log.error("sign-in failed", exc_info=True)
            self._fail(f"Signing in didn't work ({type(exc).__name__}).")
            return False
        if not who:
            self.state = SIGNED_OUT
            self._notify("G.I.L.", "You are not signed in. Open the ◈ menu and choose “Sign in…”.")
            return False
        self.username = who
        os.environ["GIL_USER"] = who
        try:
            self._start_services(who)
        except Exception as exc:
            log.error("G.I.L. could not start", exc_info=True)
            self._fail(f"G.I.L. couldn't start ({type(exc).__name__}: {exc}).")
            return False
        self.state = RUNNING
        return True

    def _fail(self, message: str) -> None:
        self.state = FAILED
        self.error = message
        self._notify("G.I.L. needs attention", message + " Open the ◈ menu → Setup & self-check.")

    def sign_in(self) -> str | None:
        """The name of the person who is in front of the Mac, or None."""
        import auth
        auth.initialize_database()
        saved = auth.get_saved_session()                        # only a few minutes old: after setup, or a quick restart
        if saved:
            log.info("sign-in: recent session for %s", saved)
            return saved
        if self._face_ready():
            try:
                import face_login
                who = face_login.scan_for_user()
                if who:
                    auth.save_session(who)
                    log.info("sign-in: recognised by face")
                    return who
            except Exception:
                log.debug("face sign-in unavailable", exc_info=True)
        who = None
        try:
            who = auth.run_web_login()
        except Exception:
            log.debug("web sign-in page failed", exc_info=True)
            who = False
        if who is False:
            who = self.password_dialog()
        if who:
            auth.save_session(who)
        return who or None

    @staticmethod
    def _face_ready() -> bool:
        return bool(setup_flow._face_names()) and setup_flow._face_models()

    @staticmethod
    def password_dialog(tries: int = 3) -> str | None:
        """A plain macOS box asking for the password, for when the sign-in page can't be shown. None if cancelled."""
        names = accounts.usernames()
        if not names:
            return None
        who = names[0]
        left = tries
        while left > 0:
            note = "" if left == tries else f" ({left} tries left)"
            script = ('text returned of (display dialog "Password for ' + who.replace('"', "'") + note +
                      '" default answer "" with hidden answer with title "G.I.L." buttons {"Cancel", "OK"} default button "OK")')
            rc, out, _ = proc.osascript(script, 300)
            if rc != 0:
                return None
            stored = accounts.sign_in(who, out.rstrip("\n"))
            if stored:
                return stored
            left -= 1
        return None

    # ── everything G.I.L. does while it is open ────────────────────────────────
    def _guard(self, what: str, fn) -> None:
        try:
            fn()
        except Exception as exc:
            log.warning("%s unavailable: %s", what, exc, exc_info=log.isEnabledFor(10))

    def _start_services(self, username: str) -> None:
        from . import shell
        log.info("starting G.I.L. for %s", username)
        self._guard("chat history", self._init_history)
        self._guard("context engines", self._start_engines)
        window = shell.MacWindow(username, opener=self._open, notifier=self._notify, quit_fn=self._quit)
        self.window = window
        from conversation_engine import ConversationEngine
        engine = ConversationEngine(username=username, window=window)
        self.engine = engine
        self._wire(window, engine, username)
        threading.Thread(target=engine.start, daemon=True, name="GIL-Engine").start()
        if self.open_chat_at_start:
            window.after(500, window.show_window)
        self._guard("update check", lambda: self._schedule_update_check(window))

    @staticmethod
    def _init_history() -> None:
        from chat_history import clear_old, init_session
        init_session()
        clear_old(days=30)

    @staticmethod
    def _start_engines() -> None:
        import context_engine
        import goal_tracker
        import proactive
        context_engine.start()
        goal_tracker.start()
        proactive.start()

    def _wire(self, window, engine, username: str) -> None:
        import proactive
        import session_manager
        proactive.set_show_callback(lambda msg: window.after(0, lambda m=msg: window.show_proactive_suggestion(m)))

        def recap(msg: str, recap_type: str = "", items=None) -> None:
            try:
                from modes import is_proactive_blocked
                if is_proactive_blocked():
                    return
            except Exception:
                pass
            engine.pending_recap_global[0] = {"type": recap_type, "items": items or []}
            threading.Thread(target=self._speak_recap, args=(engine, window, msg), daemon=True, name="GIL-RecapSpeak").start()

        self._guard("Gmail recap", lambda: self._start_recap("gmail_recap", lambda m, items=[]: recap(m, "email", items)))
        self._guard("WhatsApp recap", lambda: self._start_recap("whatsapp_recap", lambda m, items=[]: recap(m, "wa", items)))
        self._guard("Vigil", lambda: threading.Thread(target=self._host_vigil, args=(window, engine, username),
                                                      daemon=True, name="GIL-VigilHost").start())
        self._guard("model check", lambda: threading.Thread(target=self._model_check, args=(window,), daemon=True,
                                                            name="GIL-ModelHealth").start())
        self._guard("clipboard notes", self._start_notes)
        self._guard("meeting detector", self._start_meetings)

        import goal_tracker
        import context_engine
        goal_tracker.on_checkin(lambda msg: window.after(0, lambda m=msg: window.show_proactive_suggestion(m)))

        def on_ctx(ctx: dict) -> None:
            proactive.set_active_app(ctx.get("app", ""))
            session_manager.record_app_switch()
        context_engine.on_context_changed(on_ctx)

        threading.Thread(target=self._periodic_summary, args=(engine,), daemon=True, name="GIL-SummarySave").start()
        session_manager.on_shutdown(lambda msg: self._on_shutdown(engine, msg))

    @staticmethod
    def _start_recap(module: str, callback) -> None:
        import importlib
        mod = importlib.import_module(module)
        mod.set_show_callback(callback)
        mod.start_periodic_check(interval_secs=1800)

    @staticmethod
    def _speak_recap(engine, window, msg: str) -> None:
        from voice import is_speaking, speak
        from conversation_engine import ConversationEngine
        for _ in range(180):
            busy = (is_speaking() or engine.processing_lock.locked()
                    or (time.time() - engine._last_addressed_at[0]) < ConversationEngine.ATTENTION_SECS)
            if not busy:
                break
            time.sleep(1)
        else:
            return
        window.set_state("speaking", said=msg)
        speak(msg)
        window.set_state("listening")

    @staticmethod
    def _host_vigil(window, engine, username: str) -> None:
        import vigil
        import vigil_chat
        from conversation_engine import ConversationEngine
        role = vigil_chat.start(username)
        while role not in ("host", "link"):
            time.sleep(3)
            role = vigil_chat.start(username)
        vigil.set_busy_check(lambda: (engine.processing_lock.locked() or bool(getattr(engine, "_agent_running", False))
                                      or (time.time() - engine._last_addressed_at[0]) < ConversationEngine.ATTENTION_SECS))
        if role == "host":
            vigil.start()
        vigil_chat.connect_gil(send=lambda text: window._chat_send_fn(text),
                               busy=lambda: (engine.processing_lock.locked() or bool(getattr(engine, "_agent_running", False))),
                               show=lambda text: window.add_chat_message(text, "user"))
        window.gil_event = vigil_chat.gil_event

    @staticmethod
    def _model_check(window) -> None:
        import model_health
        note = model_health.report()
        if note:
            log.warning(note)
            window.add_chat_message(note, "gil")

    @staticmethod
    def _start_notes() -> None:
        import notes
        notes.start_clipboard_watcher()

    @staticmethod
    def _start_meetings() -> None:
        import meeting_detector
        import modes
        meeting_detector.set_mode_callback(modes.set_mode)
        meeting_detector.start_meeting_watcher()

    @staticmethod
    def _schedule_update_check(window) -> None:
        from updater import check_and_notify
        window.after(30_000, lambda: check_and_notify(window))

    # ── remembering the conversation ───────────────────────────────────────────
    @staticmethod
    def _save_memory(engine) -> None:
        try:
            from session_memory import save
            save(engine.brain.history)
        except Exception as exc:
            log.warning("session memory save failed: %s", exc)

    def _save_summary(self, engine) -> None:
        try:
            msgs = [h["content"] for h in engine.brain.history if h.get("role") == "user"]
            key = os.getenv("GROQ_API_KEY", "") or os.getenv("GROQ_API_KEY_2", "")
            if not msgs or not key:
                return
            import json
            import requests
            transcript = "\n".join(f"- {m[:200]}" for m in msgs)
            payload = {"model": "qwen/qwen3.8-27b", "max_tokens": 80, "temperature": 0.2, "messages": [
                {"role": "system", "content": "Reply with ONLY a JSON array of 2-5 short topic strings (2-4 words each). "
                                              'Example: ["gesture fix", "face recognition", "cursor accuracy"]'},
                {"role": "user", "content": f"User messages:\n{transcript}\n\nList main topics as JSON array."}]}
            resp = requests.post("https://api.groq.com/openai/v1/chat/completions",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                                 json=payload, timeout=8)
            topics = json.loads(resp.json()["choices"][0]["message"]["content"].strip())
            if isinstance(topics, list) and topics:
                from memory import record_task
                record_task(json.dumps(topics))
        except Exception as exc:
            log.warning("summary save failed: %s", exc)

    def _periodic_summary(self, engine) -> None:
        while not self._shut:
            time.sleep(600)
            self._save_summary(engine)
            self._save_memory(engine)

    def _on_shutdown(self, engine, msg: str) -> None:
        self._save_summary(engine)
        self._save_memory(engine)
        try:
            from voice import speak
            speak(msg)
        except Exception:
            pass

    def shutdown(self) -> None:
        """Called once when G.I.L. is quit from the menu: save, say goodbye, close the chat history."""
        if self._shut:
            return
        self._shut = True
        if self.username and self.state == RUNNING:
            try:
                import session_manager
                session_manager.trigger_shutdown(self.username)
            except Exception:
                log.debug("shutdown summary failed", exc_info=True)
            try:
                from chat_history import end_session
                end_session()
            except Exception:
                pass
        for fn in ("stop_server",):
            try:
                getattr(self.window, fn)()
            except Exception:
                pass

    # ── what the menu offers ───────────────────────────────────────────────────
    def open_chat(self) -> bool:
        if self.window is None:
            return False
        self.window.show_window()
        return True

    def wake(self) -> bool:
        if self.window is None:
            return False
        self.window.activate()
        return True

    def toggle_voice(self) -> str:
        from voice import set_voice_enabled, voice_enabled
        on = not voice_enabled()
        set_voice_enabled(on)
        return "G.I.L.'s voice is on." if on else "G.I.L. is silent now (text only)."

    def voice_is_on(self) -> bool:
        try:                                              # the config file, not the voice module: this runs on the menu's timer
            import gil_config
            return bool(gil_config.get("voice_enabled", True))
        except Exception:
            return True

    def check_updates(self) -> str:
        """A manual check: says either way."""
        try:
            from updater import fetch_latest_release
            info = fetch_latest_release()
        except Exception:
            return "I couldn't reach the update server. Check the internet."
        if not info:
            return "G.I.L. is up to date."
        if self.window is not None:
            self.window.show_update_toast(info)
        return f"Update available: {info.get('version', '')}."

    def line(self) -> str:
        if self.state == RUNNING and self.window is not None:
            return self.window.line()
        return {IDLE: "Starting…", SIGNING_IN: "Signing in…", SIGNED_OUT: "Not signed in — choose “Sign in…”",
                FAILED: "Needs attention: " + self.error[:70]}.get(self.state, self.state)

    def title(self) -> str:
        if self.state == RUNNING and self.window is not None:
            return self.window.title()
        return "◈ !" if self.state in (FAILED, SIGNED_OUT) else "◈ …"
