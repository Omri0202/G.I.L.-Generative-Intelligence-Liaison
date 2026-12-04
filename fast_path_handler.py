"""
fast_path_handler.py — G.I.L.
Every voice-input fast-path lives here as its own named function.

Why: _do_process() used to be 500+ lines of chained if/elif blocks.
     Now each fast-path is a focused function you can find in seconds.
     If WhatsApp recap breaks → look at _whatsapp().
     If camera open breaks   → look at _camera_open().

Interface
---------
Every handler:
  - Takes (text, lower, eng)  where eng = ConversationEngine instance
  - Returns True  if it handled the request (caller should return)
  - Returns False to pass through to the next handler
  - Logs at DEBUG level when it fires so the log file shows which path ran

Entry point: process(text, lower, eng) — tries handlers in order.
"""

import threading
import time
from logger import get as _get_log

log = _get_log("fast_path")


# ── Pending recap yes/no ──────────────────────────────────────────────────────

def _recap_confirm(text: str, lower: str, eng) -> bool:
    """User said yes/no to a pending WhatsApp or email recap."""
    _active = eng._pending_recap[0] or eng._pending_recap_g[0]
    if not _active:
        return False

    _YES = {"yes", "yeah", "sure", "go ahead", "read them", "read it",
            "please", "ok", "okay", "yep", "do it", "read", "go"}
    _NO  = {"no", "nope", "nah", "dont", "don't", "cancel",
            "skip", "nevermind", "never mind", "stop"}

    words = lower.split()

    if any(w in words for w in _YES):
        log.debug("fast-path: recap confirmed")
        recap = _active
        eng._pending_recap[0]   = {}
        eng._pending_recap_g[0] = {}

        def _read():
            from ears import unmute
            if recap["type"] == "wa":
                parts = []
                for m in recap["items"]:
                    preview = f': "{m["preview"]}"' if m.get("preview") else ""
                    plural  = f'{m["count"]} messages' if m.get("count", 1) > 1 else "a message"
                    parts.append(f"{plural} from {m['name']}{preview}")
                speech = ". ".join(parts) + "."
            elif recap["type"] == "email":
                parts = []
                for e in recap["items"]:
                    snippet = f" — {e['snippet']}" if e.get("snippet") else ""
                    parts.append(f"From {e['sender']}: {e['subject']}{snippet}")
                speech = ". Next: ".join(parts) + "."
            else:
                return
            unmute()
            eng.window.set_state("speaking", said=speech)
            eng._speak(speech)
            eng._last_spoke_at[0] = time.time() - 1.5
            eng._last_said[0]     = speech
            eng.window.set_state("listening")

        threading.Thread(target=_read, daemon=True, name="GIL-ReadRecap").start()
        return True

    if any(w in words for w in _NO):
        log.debug("fast-path: recap dismissed")
        eng._pending_recap[0]   = {}
        eng._pending_recap_g[0] = {}
        eng.window.set_state("listening")
        return True

    return False


# ── WhatsApp unread recap ─────────────────────────────────────────────────────

_WA_TRIGGERS = {
    "whatsapp messages", "whatsapp message", "whatsapp",
    "unread whatsapp", "any whatsapp", "check whatsapp",
    "read my whatsapp", "what's on whatsapp", "whats on whatsapp",
    "missed messages", "missed whatsapp",
}

def _whatsapp(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _WA_TRIGGERS):
        return False
    log.debug("fast-path: whatsapp recap")

    def _run():
        from ears import unmute
        unmute()
        eng.window.set_state("processing", heard=text)
        try:
            import whatsapp_recap
            msgs   = whatsapp_recap.get_unread_messages()
            speech = whatsapp_recap.build_recap_speech(msgs)
            if msgs:
                eng._pending_recap[0] = {"type": "wa", "items": msgs}
        except Exception:
            log.error("WhatsApp recap failed", exc_info=True)
            speech = "I couldn't reach WhatsApp right now. Want me to open it?"
        eng.window.set_state("speaking", said=speech)
        eng._speak(speech)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = speech
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-WARecap").start()
    return True


# ── Gmail unread recap ────────────────────────────────────────────────────────

_GMAIL_TRIGGERS = {
    "unread emails", "unread mail", "any emails", "check my email",
    "check email", "new emails", "new mail", "what emails",
    "read my emails", "read my mail", "inbox recap", "email recap",
    "missed emails", "missed mail",
}

def _gmail(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _GMAIL_TRIGGERS):
        return False
    log.debug("fast-path: gmail recap")

    def _run():
        from ears import unmute
        try:
            import gmail_recap
            emails = gmail_recap.get_unread_summary(max_results=5)
            speech = gmail_recap.build_recap_speech(emails) if emails else "No unread emails."
            if emails:
                eng._pending_recap[0] = {"type": "email", "items": emails}
        except Exception:
            log.error("Gmail recap failed", exc_info=True)
            speech = "I couldn't reach Gmail right now. Want me to open it instead?"
        eng.window.set_state("speaking", said=speech)
        unmute()
        eng._speak(speech)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = speech
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-EmailRecap").start()
    return True


# ── Face enrollment ───────────────────────────────────────────────────────────

_FACE_ENROLL_TRIGGERS = {
    "remember my face", "enroll my face", "scan my face",
    "save my face", "learn my face", "memorize my face",
}

def _face_enroll(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _FACE_ENROLL_TRIGGERS):
        return False
    log.debug("fast-path: face enrollment")

    def _run():
        from ears import unmute
        import tempfile, cv2 as _cv2
        from pathlib import Path as _P
        ack = "Scanning your face — hold still."
        eng.window.set_state("speaking", said=ack)
        unmute(); eng._speak(ack); time.sleep(1.8)
        frame_path = _P(tempfile.gettempdir()) / "gil_cam_frame.jpg"
        if not frame_path.exists():
            msg = "Open the camera first, then say remember my face."
        else:
            try:
                frame = _cv2.imread(str(frame_path))
                if frame is None:
                    raise ValueError("blank frame")
                from face_id import FaceID
                ok, detail = FaceID().enroll(frame, eng.username)
                msg = (f"Got it. I'll recognize you as {eng.username} from now on."
                       if ok else "Couldn't see your face clearly — try better lighting.")
                if not ok:
                    log.warning("face enroll failed: %s", detail)
            except Exception:
                log.error("face enroll error", exc_info=True)
                msg = "Face enrollment failed — make sure the camera is open."
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = msg
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-FaceEnroll").start()
    return True


# ── Face query ────────────────────────────────────────────────────────────────

_FACE_QUERY_TRIGGERS = {
    "who do you see", "do you recognize me", "do you know me",
    "can you identify me", "who is there", "who's there",
    "is it me", "recognize my face", "do you see me", "who am i",
}

def _face_query(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _FACE_QUERY_TRIGGERS):
        return False
    log.debug("fast-path: face query")

    def _run():
        from ears import unmute
        import tempfile, json as _j, cv2 as _cv2
        from pathlib import Path as _P
        face_file = _P(tempfile.gettempdir()) / "gil_face_state.json"
        if face_file.exists():
            try:
                state = _j.loads(face_file.read_bytes())
                nm, st = state.get("name"), state.get("status")
                if st == "match" and nm:   msg = f"Yes — I recognize you, {nm}."
                elif st == "unknown":       msg = "I see someone, but I don't recognize them."
                else:                       msg = "I can't see a face clearly right now."
                unmute(); eng.window.set_state("speaking", said=msg); eng._speak(msg)
                eng._last_spoke_at[0] = time.time() - 1.5
                eng._last_said[0]     = msg
                eng.window.set_state("listening")
                return
            except Exception:
                pass
        frame_path = _P(tempfile.gettempdir()) / "gil_cam_frame.jpg"
        if not frame_path.exists():
            msg = "Open the camera first so I can see you."
        else:
            try:
                from face_id import FaceID
                fid, frame = FaceID(), _cv2.imread(str(frame_path))
                if not fid.has_enrolled():
                    msg = "I haven't learned your face yet. Say 'remember my face' to enroll."
                else:
                    r = fid.identify(frame)
                    if r["status"] == "match":    msg = f"I see {r['name']}."
                    elif r["status"] == "unknown": msg = "I see someone, but I don't recognize them."
                    else:                          msg = "I can't detect a face — look straight at the camera."
            except Exception:
                log.error("face query error", exc_info=True)
                msg = "Face recognition isn't available right now."
        unmute(); eng.window.set_state("speaking", said=msg); eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = msg
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-FaceQuery").start()
    return True


# ── Camera status ─────────────────────────────────────────────────────────────

_CAM_STATUS_PHRASES = {
    "is the camera open", "is the camera on", "is the camera showing",
    "is the camera visible", "is the camera running", "is your camera on",
    "is your camera active", "can you see me", "are you seeing me",
    "are you looking at me", "is camera open", "is camera on",
}

def _camera_status(text: str, lower: str, eng) -> bool:
    if not any(p in lower for p in _CAM_STATUS_PHRASES):
        return False
    log.debug("fast-path: camera status")
    streaming = bool(eng._camera_win[0] and eng._camera_win[0].is_streaming())
    from gilplat import IS_MAC
    if IS_MAC:
        visible = streaming              # the Mac camera window is an app window: if it streams, it is up
    else:
        import ctypes as _ct
        u32       = _ct.windll.user32
        hwnd      = u32.FindWindowW(None, "G.I.L. Vision")
        visible   = bool(hwnd and u32.IsWindowVisible(hwnd) and not u32.IsIconic(hwnd))
    if streaming and visible:
        speech = "Yes — the camera is open and visible on your screen."
    elif streaming:
        speech = "Camera is running but the window isn't visible — bringing it up now."
        if eng._camera_win[0]:
            threading.Thread(target=eng._camera_win[0].bring_to_front,
                             daemon=True, name="GIL-CamFocus").start()
    else:
        try:
            import gesture_service
            watching = gesture_service.get().is_on() and gesture_service.viewer_alive()
        except Exception:
            watching = False
        speech = ("The camera window is closed, but the camera is on and watching for "
                  "gestures." if watching else
                  "No — the camera is closed. Say 'open camera' to start it.")
    eng.window.set_state("speaking", said=speech)
    eng._speak(speech)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    return True


# ── Camera open ───────────────────────────────────────────────────────────────

def _camera_open(text: str, lower: str, eng) -> bool:
    cam_kw = "camera" in lower or "webcam" in lower
    should_open = (
        cam_kw
        and any(w in lower for w in ("open", "show", "start", "enable",
                                     "activate", "turn on", "launch", "use"))
        and not any(w in lower for w in ("turn off", "close", "hide", "stop", "disable"))
        and not lower.startswith(("is ", "are ", "can ", "does ", "do ", "was "))
    ) or any(p in lower for p in (
        "open your eyes", "use your eyes", "turn on your camera",
        "turn on the camera", "your camera on", "start your camera",
    ))
    if not should_open:
        return False
    log.debug("fast-path: camera open")

    if eng._camera_win[0] and not eng._camera_win[0].is_alive():
        eng._camera_win[0] = None
    if eng._camera_win[0] and not eng._camera_win[0].is_streaming():
        eng._camera_win[0]._dead = True
        eng._camera_win[0] = None

    if eng._camera_win[0]:
        try:
            from gilplat import IS_MAC
            if IS_MAC:
                from mac import desktop
                desktop.focus_app("G.I.L.")
            else:
                import ctypes as _ct
                hwnd = _ct.windll.user32.FindWindowW(None, "G.I.L. Vision")
                if hwnd:
                    _ct.windll.user32.ShowWindow(hwnd, 9)
                    _ct.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        speech = "Camera's already up. Say 'what do you see' to analyze."
    else:
        def _cam_closed():
            if eng._camera_win[0] is _cam:
                eng._camera_win[0] = None
            eng._stop_gesture_watcher()
        try:
            from eyes import CameraWindow
            _cam = CameraWindow(on_close=_cam_closed)
            eng._camera_win[0] = _cam
            eng._start_gesture_watcher()
            threading.Thread(target=_cam.bring_to_front,
                             daemon=True, name="GIL-CamFocus").start()
            speech = "Camera's up."
        except Exception:
            log.error("camera open failed", exc_info=True)
            speech = "Couldn't open the camera. Make sure it's connected."

    eng.window.set_state("speaking", said=speech)
    eng._speak(speech)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    return True


# ── Camera close ──────────────────────────────────────────────────────────────

def _camera_close(text: str, lower: str, eng) -> bool:
    cam_kw = "camera" in lower or "webcam" in lower
    should_close = (
        cam_kw and any(w in lower for w in ("close", "hide", "stop",
                                             "disable", "turn off", "shut"))
    ) or "close your eyes" in lower
    if not should_close:
        return False
    log.debug("fast-path: camera close")

    from eyes import _FRAME_FILE as _FF, _KILL_FILE as _KF
    try:
        import gesture_service
        _svc = gesture_service.get()
    except Exception:
        _svc = None
    window_up = bool(eng._camera_win[0] and eng._camera_win[0].is_alive())
    running = (
        window_up
        or (_FF.exists() and time.time() - _FF.stat().st_mtime < 2.0)
    )
    if _svc and _svc.is_on() and not window_up:
        # The only camera process is the one watching for gestures — don't
        # quietly kill it; say how to stop it.
        speech = ("There's no camera window open — the camera is just watching for "
                  "gestures. Say 'turn off gestures' to stop that.")
    elif running:
        if eng._camera_win[0]:
            eng._camera_win[0].close()
        else:
            try:
                _KF.write_text("kill"); time.sleep(0.4)
                _FF.unlink(missing_ok=True); _KF.unlink(missing_ok=True)
            except Exception:
                pass
        eng._camera_win[0] = None
        eng._stop_gesture_watcher()
        speech = ("Camera window closed — gestures are still on."
                  if _svc and _svc.is_on() else "Camera closed.")
    else:
        speech = "Camera isn't open."
    eng.window.set_state("speaking", said=speech)
    eng._speak(speech)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    return True


# ── Vision / identify ─────────────────────────────────────────────────────────

_VISION_PHRASES = {
    "what is this", "what is that", "what's this", "what's that",
    "what are these", "what am i holding", "what do you see",
    "identify this", "identify that", "describe what you see",
    "what brand", "what model", "what color is this",
    "can you read this", "what does it say", "look at this",
    "look at that", "take a look", "what do i have", "recognize this",
    "what's in my hand", "what is in my hand", "look at my hand",
    "see what i", "look at me",
}

def _vision(text: str, lower: str, eng) -> bool:
    if not any(p in lower for p in _VISION_PHRASES):
        return False
    log.debug("fast-path: vision query")

    def _run(q=text):
        from ears import unmute
        eng.window.set_state("speaking", said="On it.")
        eng._speak("On it.")
        cam_open = eng._camera_win[0] and eng._camera_win[0].is_streaming()
        from eyes import viewer_frame
        shared = None if cam_open else viewer_frame()      # the gesture camera is already on
        if not cam_open and not shared:
            def _cb():
                if eng._camera_win[0] is _tc:
                    eng._camera_win[0] = None
            try:
                from eyes import CameraWindow
                _tc = CameraWindow(on_close=_cb)
                eng._camera_win[0] = _tc
                threading.Thread(target=_tc.bring_to_front,
                                 daemon=True, name="GIL-CamFocus").start()
                cam_open = True
            except Exception:
                log.error("camera open for vision failed", exc_info=True)
        if shared:
            frame = shared
        elif cam_open and eng._camera_win[0]:
            frame = eng._camera_win[0].get_current_frame()
        else:
            from eyes import capture_frame
            frame = capture_frame()
        if not frame:
            result = "I can't see anything — open the camera first."
        else:
            try:
                from eyes import analyze_frame
                result = analyze_frame(frame, question=q)
            except Exception:
                log.error("vision analysis failed", exc_info=True)
                result = "Vision analysis failed."
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-Identify").start()
    return True


# ── Website generation ────────────────────────────────────────────────────────

import re as _re

_WEB_NOUNS = {
    "website", "web site", "webpage", "web page", "landing page", "landing",
    "web app", "web application", "html page", "html site", "front page",
    "home page", "site", "homepage", "front end", "frontend",
}
_WEB_VERBS = {
    "build", "create", "make", "generate", "design", "write",
    "want", "need", "give me", "show me", "get me",
}
_WEB_DIRECT_RE = _re.compile(
    r"\b(build|create|make|generate|design|want|need)\b.{0,40}"
    r"\b(website|webpage|landing|web app|site|homepage|frontend)\b",
)

def _webgen(text: str, lower: str, eng) -> bool:
    if not (
        (any(n in lower for n in _WEB_NOUNS) and any(v in lower for v in _WEB_VERBS))
        or _WEB_DIRECT_RE.search(lower)
    ):
        return False
    # Overheard conversation must never build a website — only run when the
    # user actually addressed GIL (named him, typed it, or answered his question)
    if not eng.creation_allowed():
        log.info("webgen suppressed — GIL wasn't addressed: %r", text[:50])
        eng.window.set_state("listening")
        return True
    log.debug("fast-path: website generation")

    def _run(utterance=text):
        from ears import unmute
        ack = "On it — give me about 30 seconds."
        eng.window.set_state("speaking", said=ack)
        eng._last_spoke_at[0] = time.time() + 120
        eng._speak(ack)
        eng._last_spoke_at[0] = time.time()
        eng._last_said[0]     = ack
        eng.window.show_webgen_progress()
        html_path = None
        try:
            from webgen import generate as _wg, generate_for_project as _wgp, _find_web_project
            proj   = _find_web_project(utterance)
            result, html_path = _wgp(proj) if proj else _wg(utterance)
        except Exception as exc:
            log.error("webgen failed", exc_info=True)
            result = f"Website generation failed — {exc.__class__.__name__}."
            eng._last_spoke_at[0] = time.time()
        eng.window.close_webgen_progress(); unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
        if html_path:
            eng.window.send_rich_to_chat("website", html_path)

    threading.Thread(target=_run, daemon=True, name="GIL-WebGen").start()
    return True


# ── Fast URL open ─────────────────────────────────────────────────────────────

def _fast_url(text: str, lower: str, eng) -> bool:
    from fast_paths import fast_url_resolve
    result = fast_url_resolve(text)
    if not result:
        return False
    url, label = result
    log.debug("fast-path: url open -> %s", url)
    from actions import open_url
    threading.Thread(target=open_url, args=(url,), daemon=True).start()
    speech = f"{label}."
    eng.window.set_state("speaking", said=speech)
    eng._speak(speech)
    eng._last_spoke_at[0] = time.time()
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    return True


# ── Mode command ──────────────────────────────────────────────────────────────

_MODE_MAP = {
    "do not disturb": "dnd", "dnd mode": "dnd", "dnd": "dnd",
    "study mode": "study", "studying mode": "study",
    "fun mode": "fun", "normal mode": "normal", "reset mode": "normal",
}

def _mode(text: str, lower: str, eng) -> bool:
    matched = next((v for k, v in _MODE_MAP.items() if k in lower), None)
    if not matched:
        return False
    log.debug("fast-path: mode -> %s", matched)
    from modes import set_mode
    result = set_mode(matched)
    eng.window.set_state("speaking", said=result)
    eng._speak(result)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0]     = result
    eng.window.set_state("listening")
    return True


# ── YouTube search ────────────────────────────────────────────────────────────

def _youtube(text: str, lower: str, eng) -> bool:
    from fast_paths import fast_youtube_resolve
    url = fast_youtube_resolve(text)
    if not url:
        return False
    log.debug("fast-path: youtube -> %s", url[:60])
    from actions import open_url
    from ears import unmute
    threading.Thread(target=open_url, args=(url,), daemon=True).start()
    speech = "Here you go."
    eng.window.set_state("speaking", said=speech)
    unmute(); eng._speak(speech)
    eng._last_spoke_at[0] = time.time()
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    if eng._active_project[0]:
        try:
            from learning_projects import add_resource
            add_resource(eng._active_project[0], "video", url, text[:80])
        except Exception:
            pass
    return True


# ── Learning project open ─────────────────────────────────────────────────────

_PROJ_OPEN_WORDS = {"open", "show", "enter", "access", "continue",
                    "go to", "load", "see", "view", "bring up"}

def _project_open(text: str, lower: str, eng) -> bool:
    if not (("project" in lower or "projects" in lower)
            and any(w in lower for w in _PROJ_OPEN_WORDS)):
        return False
    log.debug("fast-path: project open")
    try:
        from learning_projects import list_all, load
        projects = list_all()
        if not projects:
            speech = "No learning projects saved yet."
        else:
            _SKIP = {"my", "the", "a", "an", "i", "open", "show", "enter",
                     "access", "continue", "load", "see", "view", "project",
                     "projects", "bring", "up", "go", "to", "want", "please"}
            words = {w for w in lower.split() if w not in _SKIP and len(w) > 2}
            matched, best = None, 0
            for p in projects:
                nw  = {w for w in p["name"].lower().split() if len(w) > 2}
                sc  = len(nw & words) * 2 + sum(
                    1 for uw in words for nw2 in nw if uw in nw2 or nw2 in uw
                )
                if sc > best:
                    best, matched = sc, p["name"]
            if matched:
                eng._active_project[0] = matched
                data    = load(matched)
                models  = [r for r in data.get("resources", []) if r.get("type") == "3d_model"]
                studios = [r for r in data.get("resources", []) if r.get("type") == "3d_studio"]
                last    = data["sessions"][-1] if data["sessions"] else None
                eng.window.after(0, lambda m=matched: eng.window.open_project_view(m))
                if models:
                    eng.window.show_3d(models[0].get("url", "sphere"))
                if studios:
                    def _reopen(s=studios):
                        from studio3d import reopen_studio
                        for r in s[:3]:
                            reopen_studio(r.get("url", "")); time.sleep(1.5)
                    threading.Thread(target=_reopen, daemon=True,
                                     name="GIL-ReopenStudio").start()
                last_q = (last["conversations"][-1]["user"][:60]
                          if last and last["conversations"] else "—")
                speech = (f"Opening {matched} — {len(data['sessions'])} sessions. "
                          + ("Your 3D creation is back up."
                             if (models or studios)
                             else f"Last topic: {last_q}."))
            else:
                names  = ", ".join(p["name"] for p in projects[:6])
                speech = f"Your learning projects: {names}. Which one?"
        from ears import unmute
        unmute()
        eng.window.set_state("speaking", said=speech)
        eng._speak(speech)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = speech
        eng.window.set_state("listening")
    except Exception:
        log.error("project open failed", exc_info=True)
        return False
    return True


# ── Study subject fast-path ───────────────────────────────────────────────────

_SUBJECT_KEYWORDS = {
    "math": "Math", "algebra": "Algebra", "calculus": "Calculus",
    "geometry": "Geometry", "physics": "Physics", "chemistry": "Chemistry",
    "biology": "Biology", "history": "History",
    "computer science": "Computer Science", "programming": "Programming",
    "python": "Python", "economics": "Economics",
    "statistics": "Statistics", "trigonometry": "Trigonometry",
}

def _study(text: str, lower: str, eng) -> bool:
    from fast_paths import fast_study_resolve
    result = fast_study_resolve(text)
    if not result:
        return False
    log.debug("fast-path: study subject")
    speech, url = result
    for kw, proj_name in _SUBJECT_KEYWORDS.items():
        if kw in lower and eng._active_project[0] != proj_name:
            eng._active_project[0] = proj_name
            break
    if url:
        from actions import open_url
        threading.Thread(target=open_url, args=(url,), daemon=True).start()
    from ears import unmute
    eng.window.set_state("speaking", said=speech)
    eng._speak(speech)
    eng._last_spoke_at[0] = time.time()
    eng._last_said[0]     = speech
    eng.window.set_state("listening")
    if eng._active_project[0]:
        try:
            from learning_projects import add_conversation
            add_conversation(eng._active_project[0], text, speech)
        except Exception:
            pass
    return True


# ── Subject keyword auto-detect (side effect — no early return) ───────────────

def _subject_autodetect(text: str, lower: str, eng) -> bool:
    """Tag the active learning project from subject keywords. Never handles."""
    for kw, proj_name in _SUBJECT_KEYWORDS.items():
        if kw in lower and any(t in lower for t in {
            "studying", "learning", "working on", "doing",
            "help me with", "explain", "teach",
        }):
            if eng._active_project[0] != proj_name:
                eng._active_project[0] = proj_name
                log.info("active project set: %s", proj_name)
            break
    return False   # always pass through


# ── Image generation ──────────────────────────────────────────────────────────

_IMAGE_VERBS   = {"generate", "create", "make", "draw", "paint", "illustrate", "design"}
_IMAGE_NOUNS   = {"image", "photo", "picture", "illustration", "artwork",
                  "drawing", "painting", "poster", "wallpaper", "logo"}
_IMAGE_EXCLUDE = {"website", "webpage", "web", "site", "app"}

def _image_gen(text: str, lower: str, eng) -> bool:
    """Detect image generation requests and produce with Pollinations/FLUX."""
    words = set(lower.split())
    has_verb = bool(words & _IMAGE_VERBS)
    has_noun = bool(words & _IMAGE_NOUNS)
    if not (has_verb and has_noun):
        return False
    # Don't steal website-generation requests
    if any(w in lower for w in _IMAGE_EXCLUDE):
        return False
    if not eng.creation_allowed():
        log.info("image gen suppressed — GIL wasn't addressed: %r", text[:50])
        eng.window.set_state("listening")
        return True
    log.debug("fast-path: image generation")

    # Strip the command prefix to get the actual description
    import re as _re
    desc = _re.sub(
        r"^(please\s+)?(generate|create|make|draw|paint|illustrate|design)\s+"
        r"(me\s+)?(an?\s+)?(image|photo|picture|illustration|artwork|drawing|painting|poster|wallpaper|logo)"
        r"(\s+of)?\s*",
        "", lower, flags=_re.IGNORECASE,
    ).strip() or text

    def _run(description=desc):
        from ears import unmute
        ack = "Generating your image — about 15 seconds."
        eng.window.set_state("speaking", said=ack)
        eng._speak(ack)

        img_path = None
        try:
            from image_gen import generate, open_image, infer_dimensions
            w, h = infer_dimensions(description)
            img_path = generate(description, width=w, height=h)
            open_image(img_path)
            result = f"Done. Saved as {img_path.name}."
        except Exception:
            log.error("image generation failed", exc_info=True)
            result = "Image generation failed — check your internet connection."

        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
        if img_path:
            eng.window.send_rich_to_chat("image", img_path)

    threading.Thread(target=_run, daemon=True, name="GIL-ImageGen").start()
    return True


# ── Developer mode activation ────────────────────────────────────────────────

_DEV_MODE_ON  = {"activate developer mode", "developer mode on", "enable developer mode",
                 "dev mode", "activate dev mode", "turn on developer mode",
                 "start developer mode", "switch to developer mode"}
_DEV_MODE_OFF = {"deactivate developer mode", "developer mode off", "disable developer mode",
                 "turn off developer mode", "exit developer mode"}

def _dev_mode_toggle(text: str, lower: str, eng) -> bool:
    if any(t in lower for t in _DEV_MODE_OFF):
        log.debug("fast-path: deactivate developer mode")
        from dev_config import disable
        disable()
        speech = "Developer mode deactivated."
        eng.window.set_state("speaking", said=speech)
        eng._speak(speech)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = speech
        eng.window.set_state("listening")
        return True

    if not any(t in lower for t in _DEV_MODE_ON):
        return False
    log.debug("fast-path: activate developer mode")

    def _activate():
        from ears import unmute
        from dev_config import is_enabled
        if is_enabled():
            speech = "Developer mode is already active."
            unmute()
            eng.window.set_state("speaking", said=speech)
            eng._speak(speech)
            eng._last_spoke_at[0] = time.time() - 1.5
            eng._last_said[0]     = speech
            eng.window.set_state("listening")
            return
        # Show setup wizard
        speech = "Opening developer setup."
        eng.window.set_state("speaking", said=speech)
        eng._speak(speech)
        def _launch_wizard():
            from dev_setup_wizard import run_dev_wizard
            completed = run_dev_wizard(eng.window)
            unmute()
            if completed:
                result = "Developer mode is now active. Git, GitHub, Docker, code search — all ready."
            else:
                result = "Developer setup cancelled."
            eng.window.set_state("speaking", said=result)
            eng._speak(result)
            eng._last_spoke_at[0] = time.time() - 1.5
            eng._last_said[0]     = result
            eng.window.set_state("listening")
        eng.window.after(500, _launch_wizard)
    threading.Thread(target=_activate, daemon=True, name="GIL-DevMode").start()
    return True


# ── Developer fast-paths ──────────────────────────────────────────────────────

_GIT_STATUS_TRIGGERS  = {"git status","what changed","what's changed","any changes",
                          "uncommitted changes","working tree","repo status"}
_GIT_PUSH_TRIGGERS    = {"git push","push to origin","push it","push the code"}
_GIT_PULL_TRIGGERS    = {"git pull","pull latest","pull from origin","update the repo"}
_RUN_TEST_TRIGGERS    = {"run tests","run the tests","run test","test it","npm test",
                          "pytest","run unit tests","run specs"}
_DOCKER_PS_TRIGGERS   = {"docker ps","containers running","list containers",
                          "what containers","docker status"}

def _dev_git_status(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _GIT_STATUS_TRIGGERS):
        return False
    log.debug("fast-path: git status")
    def _run():
        from ears import unmute
        from dev_git import status
        result = status()
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
    threading.Thread(target=_run, daemon=True, name="GIL-GitStatus").start()
    return True

def _dev_git_push(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _GIT_PUSH_TRIGGERS):
        return False
    log.debug("fast-path: git push")
    def _run():
        from ears import unmute
        from dev_git import push
        result = push()
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
    threading.Thread(target=_run, daemon=True, name="GIL-GitPush").start()
    return True

def _dev_git_pull(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _GIT_PULL_TRIGGERS):
        return False
    log.debug("fast-path: git pull")
    def _run():
        from ears import unmute
        from dev_git import pull
        result = pull()
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
    threading.Thread(target=_run, daemon=True, name="GIL-GitPull").start()
    return True

def _dev_run_tests(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _RUN_TEST_TRIGGERS):
        return False
    log.debug("fast-path: run tests")
    def _run():
        from ears import unmute
        from dev_runner import run_tests
        ack = "Running tests..."
        eng.window.set_state("speaking", said=ack)
        eng._speak(ack)
        result = run_tests()
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
    threading.Thread(target=_run, daemon=True, name="GIL-RunTests").start()
    return True

def _dev_docker_ps(text: str, lower: str, eng) -> bool:
    if not any(t in lower for t in _DOCKER_PS_TRIGGERS):
        return False
    log.debug("fast-path: docker ps")
    def _run():
        from ears import unmute
        from dev_docker import containers
        result = containers()
        unmute()
        eng.window.set_state("speaking", said=result)
        eng._speak(result)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = result
        eng.window.set_state("listening")
    threading.Thread(target=_run, daemon=True, name="GIL-DockerPS").start()
    return True


# ── Master entry point ────────────────────────────────────────────────────────

_FIX_YES = {"yes", "yeah", "sure", "go ahead", "do it", "fix it", "run it",
            "ok", "okay", "yep", "please", "go", "approve", "approved"}
_FIX_NO  = {"no", "nope", "nah", "dont", "don't", "cancel", "skip",
            "nevermind", "never mind", "stop", "not now", "decline"}


def _fix_confirm(text: str, lower: str, eng) -> bool:
    """
    Routes yes/no answers to (1) the coding agent's approval gate for a
    specific change, or (2) a pending fix offer — which launches the agent.
    """
    words = set(lower.replace(".", "").replace(",", "").split())

    # 0. GIL is waiting for permission to access a folder on the computer
    fa = getattr(eng, "_pending_file_access", None)
    if fa:
        always = any(w in words for w in ("always", "remember", "forever"))
        if (words & _FIX_YES) or always:
            eng._pending_file_access = None
            import file_access
            file_access.grant(fa["folder"], remember=always)
            log.info("file access granted: %s (remember=%s)", fa["folder"], always)
            try:
                threading.Thread(target=fa["on_approved"], daemon=True,
                                 name="GIL-FileAccess").start()
            except Exception:
                pass
            return True
        if words & _FIX_NO:
            eng._pending_file_access = None
            eng.window.add_chat_message(
                "Understood — I won't access that folder.", "gil")
            eng.window.set_state("listening")
            return True
        return False

    # 1. The coding agent is waiting for approval on a specific step
    gate = getattr(eng, "_agent_gate", None)
    if gate:
        if words & _FIX_YES:
            gate["approved"] = True
            gate["event"].set()
            log.debug("fast-path: agent step approved")
            return True
        if words & _FIX_NO:
            gate["approved"] = False
            gate["event"].set()
            log.debug("fast-path: agent step declined")
            return True
        return False   # unrelated speech — keep waiting

    # 2. A diagnosed fix is waiting for permission to start
    pending = getattr(eng, "_pending_fix", None)
    if not pending:
        return False

    if words & _FIX_YES:
        eng._pending_fix = None
        log.debug("fast-path: fix confirmed — launching code agent")
        import code_agent
        if isinstance(pending, dict):
            code_agent.run_async(eng, pending.get("task", ""),
                                 pending.get("commands") or None)
        else:   # legacy: bare command list
            code_agent.run_async(eng, "Apply this fix and verify it works.",
                                 list(pending))
        msg = "On it — I'll ask before I change anything."
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0]     = msg
        return True

    if words & _FIX_NO:
        eng._pending_fix = None
        log.debug("fast-path: fix dismissed")
        msg = "Okay, skipped. The plan stays in the chat if you change your mind."
        eng.window.add_chat_message(msg, "gil")
        eng.window.set_state("listening")
        return True

    return False


# ── Gestures: on / off / setup, and the startup question ─────────────────────

_GESTURE_WORDS = ("gesture", "מחוות", "תנועות יד", "ג'סטות", "גסטות", "ג׳סטות")
_GESTURE_ON    = ("turn on", "switch on", "start", "enable", "activate", "begin", "launch",
                  "fire up", "use gesture", "use my hands", "watch my hands",
                  "תדליק", "הדלק", "הפעל", "תפעיל", "תתחיל", "התחל")
_GESTURE_OFF   = ("turn off", "switch off", "stop", "disable", "deactivate", "shut off",
                  "תכבה", "כבה", "תפסיק", "הפסק", "בטל", "תבטל", "סגור")

# "gesture on", "gestures mode off", "turn gesture detection on", "put on gestures" — the
# plain "on"/"off" forms, which don't contain a verb. "on"/"off" must END the request (or be
# followed by a courtesy word): "show the gestures on the screen" is not a command.
_G_NAME  = r"(?:hand\s+)?gestures?(?:\s+(?:mode|detection|control|recognition|tracking))?"
_G_TAIL  = r"(?=\s*$|\s+(?:please|now|again|for me|thanks|thank you|pls)\b)"
_G_ON_RE   = _re.compile(rf"\b{_G_NAME}\s+on\b{_G_TAIL}|\bon\s+(?:the\s+|my\s+)?{_G_NAME}\b")
_G_OFF_RE  = _re.compile(rf"\b{_G_NAME}\s+off\b{_G_TAIL}|\boff\s+(?:the\s+|my\s+)?{_G_NAME}\b")
# just "gesture mode" / "gestures" / "please gesture detection" — said to G.I.L., it means "on"
_G_BARE_RE = _re.compile(rf"^(?:(?:please|can you|could you|hey|gil)\s+)*{_G_NAME}(?:\s+(?:please|now))?$")
_G_NOT_RE  = _re.compile(r"\b(?:don'?t|do not|dont|never|not|without)\b")
_GESTURE_SETUP = ("setup", "set up", "set-up", "wizard", "customize", "customise",
                  "configure", "change what", "what each", "personalize", "personalise",
                  "הגדר", "תגדיר", "התאם")
_GESTURE_SETTINGS = ("settings", "preferences", "open gesture", "show gesture",
                     "edit gesture", "manage gesture", "הגדרות")
_GESTURE_STATE_Q = ("are gestures on", "are the gestures on", "are my gestures on",
                    "is gesture", "are gestures running", "are gestures active",
                    "gesture status", "gestures status", "are the gestures running")
_GESTURE_TALK  = ("project", "build ", "write ", "create ", "make me", "code", "tutorial",
                  "train", "learn about", "explain", "what is", "what are", "what's",
                  "how do", "how does", "how to", "why ", "algorithm", "library")
_GESTURE_NEVER = ("never ask", "stop asking", "don't ask", "do not ask", "dont ask",
                  "no need to ask", "אל תשאל")
_GESTURE_AUTO  = ("always turn on", "always on", "automatically", "every time you start",
                  "when you start", "on startup", "at startup", "תמיד")


def _gesture_say(eng, msg: str, speak: bool = True) -> None:
    eng.window.add_chat_message(msg, "gil")
    if speak:
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0] = msg
    eng.window.set_state("listening")


# The startup question switches the camera on, so what counts as "yes" is strict:
# the WHOLE reply must be made of answer words. (The coding agent's looser yes/no
# sets treat a bare "go" as yes — "I'm going to go." must never turn the camera on.)
_GA_YES      = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "definitely", "absolutely",
                "כן", "בטח", "תדליק", "תפעיל", "הדלק", "הפעל"}
_GA_YES_FILL = {"please", "thanks", "thank", "you", "it", "them", "on", "turn", "do", "go", "ahead",
                "of", "course", "gesture", "gestures", "detection", "and", "now", "sounds", "good",
                "great", "why", "not", "בבקשה", "תודה"}
_GA_YES_PHR  = ("turn it on", "turn them on", "turn on", "go ahead", "do it", "of course",
                "sounds good", "why not")
_GA_NO       = {"no", "nope", "nah", "later", "cancel", "skip", "לא"}
_GA_NO_FILL  = {"thanks", "thank", "you", "not", "now", "today", "maybe", "please", "right",
                "dont", "i", "בבקשה", "תודה", "עכשיו"}
_GA_NO_PHR   = ("not now", "not today", "maybe later", "no thanks", "no thank you", "לא עכשיו")
_GA_ALWAYS   = {"always", "תמיד"}
_GA_NEVER_W  = {"never", "לעולם"}


def gesture_answer(lower: str) -> str | None:
    """'yes' | 'always' | 'no' | 'never' | None — what a short reply says to
    "want me to turn on gesture detection?". None means it isn't an answer."""
    text = lower.replace("’", "'")
    words = [w for w in _re.sub(r"[^\w\s']", " ", text).replace("'", "").split() if w]
    if not words or len(words) > 7:
        return None
    ws = set(words)
    if any(p in text for p in _GESTURE_NEVER) and len(words) <= 7:
        return "never"
    if ws & _GA_NEVER_W and len(words) <= 3 and ws <= (_GA_NEVER_W | {"no", "thanks", "ever", "thank", "you"}):
        return "never"
    yes_hit = bool(ws & _GA_YES) or any(p in text for p in _GA_YES_PHR)
    no_hit  = bool(ws & _GA_NO) or any(p in text for p in _GA_NO_PHR)
    if "not" in ws and "why" not in ws:
        yes_hit = False                                  # "not now", "not sure" — a negation is never a yes
    if yes_hit and no_hit:
        return None                                      # "no … yes" — don't guess
    if ws & _GA_ALWAYS and ws <= (_GA_ALWAYS | _GA_YES | _GA_YES_FILL | {"keep", "every", "time"}):
        return "always"
    if no_hit and ws <= (_GA_NO | _GA_NO_FILL):
        return "no"
    if yes_hit and ws <= (_GA_YES | _GA_YES_FILL):
        return "yes"
    return None


def _gesture_ask_confirm(text: str, lower: str, eng) -> bool:
    """A yes/no to "want me to turn on gesture detection?" — only while that
    question is actually waiting, so an ordinary "yes" is never taken for it."""
    if getattr(eng, "_pending_gesture_ask", 0.0) <= time.time():
        return False
    choice = gesture_answer(lower)
    if choice is None:
        return False
    log.info("fast-path: gesture question answered %r", choice)

    def _run():
        msg = eng._gesture_service().answer_ask(choice)
        if msg:
            _gesture_say(eng, msg)
    threading.Thread(target=_run, daemon=True, name="GIL-GestureAnswer").start()
    return True


def _gestures_cmd(text: str, lower: str, eng) -> bool:
    """"turn on gestures" · "turn off gestures" · "gesture setup" · "are gestures on"."""
    t = lower.strip(" .!?,")
    if not any(w in t for w in _GESTURE_WORDS) or len(t.split()) > 14:
        return False
    if any(w in t for w in _GESTURE_TALK):      # a question or a coding task that merely mentions gestures
        return False
    svc = eng._gesture_service()
    import gesture_catalog

    if any(p in t for p in _GESTURE_NEVER):
        gesture_catalog.set_pref("startup", "off")
        _gesture_say(eng, "Okay, I won't ask about gestures again. Say “turn on gestures” "
                          "whenever you want them.")
        return True

    if any(p in t for p in _GESTURE_STATE_Q):
        if svc.is_on():
            _gesture_say(eng, "Yes — gesture detection is on. You'll see the badge on your screen.")
        else:
            _gesture_say(eng, "No, gestures are off. Say “turn on gestures” to start them.")
        return True

    wants_hub = any(p in t for p in _GESTURE_SETUP) or any(p in t for p in _GESTURE_SETTINGS)
    if wants_hub and svc.unavailable():      # e.g. the downloaded app has no camera tools
        _gesture_say(eng, svc.unavailable())
        return True

    if any(p in t for p in _GESTURE_SETUP):
        log.info("fast-path: gesture setup")
        _gesture_say(eng, "Opening the gesture setup — I'll walk you through it.")
        threading.Thread(target=lambda: svc.open_hub(setup=True), daemon=True,
                         name="GIL-GestureHub").start()
        return True

    if any(p in t for p in _GESTURE_SETTINGS):
        log.info("fast-path: gesture settings")
        _gesture_say(eng, "Opening gesture settings.", speak=False)
        threading.Thread(target=lambda: svc.open_hub(setup=False), daemon=True,
                         name="GIL-GestureHub").start()
        return True

    wants_off = any(p in t for p in _GESTURE_OFF) or bool(_G_OFF_RE.search(t))
    wants_on  = any(p in t for p in _GESTURE_ON) or bool(_G_ON_RE.search(t))
    if not wants_on and not wants_off and _G_BARE_RE.match(t):
        wants_on = True                 # "gesture mode" — said to G.I.L., that can only mean "start it"
    if (wants_on or wants_off) and _G_NOT_RE.search(t):
        return False                    # "don't turn on gestures" — never act on the opposite of what was said
    if wants_on and wants_off:          # "stop and start" — unclear, leave it to the brain
        return False

    if wants_off:
        log.info("fast-path: gestures off")

        def _off():
            _gesture_say(eng, svc.stop())
        threading.Thread(target=_off, daemon=True, name="GIL-GestureOff").start()
        return True

    if wants_on:
        log.info("fast-path: gestures on")
        always = any(p in t for p in _GESTURE_AUTO)

        def _on():
            if always:
                gesture_catalog.set_pref("startup", "on")
            msg = svc.start()
            if not svc.is_on():
                _gesture_say(eng, msg)
                return
            out = "Gesture detection is on — you'll see the badge on your screen."
            if always:
                out += " I'll turn it on every time I start."
            if not gesture_catalog.prefs()["setup_done"]:
                out += " Let's choose what each gesture does."
                threading.Timer(1.0, lambda: svc.open_hub(setup=True)).start()
            _gesture_say(eng, out)
        threading.Thread(target=_on, daemon=True, name="GIL-GestureOn").start()
        return True

    return False


_VOICE_OFF = ("voice off", "mute yourself", "stop talking", "text only",
              "turn off your voice", "be quiet", "silent mode", "disable voice")
_VOICE_ON  = ("voice on", "unmute yourself", "start talking", "speak again",
              "turn on your voice", "enable voice", "talk to me again")


def _voice_toggle(text: str, lower: str, eng) -> bool:
    """User decides whether GIL speaks at all — chat always keeps working."""
    from voice import set_voice_enabled, stop_speaking
    if any(p in lower for p in _VOICE_OFF):
        set_voice_enabled(False)
        stop_speaking()   # silence anything already playing
        eng.window.add_chat_message(
            "Voice off — I'll answer here in the chat only. "
            "Say or type 'voice on' anytime.", "gil")
        eng.window.set_state("listening")
        log.info("voice disabled by user")
        return True
    if any(p in lower for p in _VOICE_ON):
        set_voice_enabled(True)
        msg = "Voice is back on."
        eng.window.add_chat_message(msg, "gil")
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0] = msg
        eng.window.set_state("listening")
        log.info("voice enabled by user")
        return True
    return False


_VIGIL_OPEN = ("open vigil", "vigil mode", "start vigil", "activate vigil",
               "open the vigil", "go to vigil", "show vigil", "show me vigil",
               "תפתח את ויג'יל", "פתח את ויג'יל", "תפתח את ויגיל", "פתח את ויגיל")


def _vigil_open(text: str, lower: str, eng) -> bool:
    """'open vigil' — the separate chat where GIL texts you what he's watching."""
    t = lower.strip(" .!?")
    if t != "vigil" and not any(p in t for p in _VIGIL_OPEN):
        return False
    if len(t.split()) > 6:        # a sentence that only mentions Vigil isn't a command
        return False
    import vigil_chat
    ok = vigil_chat.open_window()
    eng.window.add_chat_message("Opening Vigil — I'll text you there 👀" if ok else
                                "I couldn't open the Vigil window just now.", "gil")
    return True


def _undo_agent(text: str, lower: str, eng) -> bool:
    """'undo your changes' — restore every file the code agent touched."""
    if not any(p in lower for p in ("undo your changes", "undo the changes",
                                    "undo the fix", "revert your changes",
                                    "undo what you did", "restore the files")):
        return False
    import code_agent
    result = code_agent.undo_all_changes()
    eng.window.add_chat_message(result, "gil")
    eng.window.set_state("speaking", said=result)
    eng._speak(result)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0] = result
    eng.window.set_state("listening")
    return True


# Time-sensitive topics NEVER get answered from training memory — they go
# straight to live web research (deterministic; the LLM has no say in it).
_LIVE_SIGNALS = (
    "transfer", "latest", " news", "score", "standings", "price of",
    "stock", "crypto", "what happened", "update on", "currently",
    "right now", "this week", "this season", "this year", "released",
    "election", "who won", "did they win", "fixture", "injur",
    "signed", "signing", "signings", "sold", "loaned", "sacked", "hired",
    # Current conditions and prices. Answering these from memory, the brain
    # invented a Tel Aviv forecast and quoted a years-old Bitcoin price.
    "weather", "forecast", "headlines", "top headline", "bitcoin",
    "exchange rate", "מזג האוויר", "מזג אוויר", "תחזית", "חדשות", "כותרות",
    "ביטקוין", "שער הדולר", "שער היורו", "מי ניצח",
)
_FOLLOWUP_WORDS = ("they", "them", "their", "he", "she", "it", "that",
                   "those", "and what", "what about", "how about")
_LIVE_EXCLUDE = ("website", "image", "picture", "photo", "open ", "play ",
                 "volume", "remind", "file", "folder", "screenshot",
                 "wallpaper", "3d")


# The user is TELLING GIL something, not asking him to look it up.
_TELL_PREFIXES = (
    "remember that", "remember ", "note that", "keep in mind", "for the record",
    "just so you know", "fyi", "i want you to know", "don't forget",
    "make a note", "take note", "save this", "my name is", "i live in",
    "i work", "i'm working", "im working", "i am working", "my ", "our ",
    "we have", "i have", "i will", "i'll ", "we're", "i'm going", "im going",
    "there's a", "the meeting", "the plan is", "reminder",
)
_QUESTION_WORDS = (
    "what", "who", "when", "where", "why", "how", "which", "whose",
    "is ", "are ", "was ", "were ", "do ", "does ", "did ", "can ", "could ",
    "should ", "will ", "would ", "tell me", "look up", "search", "find out",
    "do you know", "any news", "what's the", "whats the", "give me the latest",
    # Hebrew: without these a spoken Hebrew question (no "?") read as a
    # statement, so it never reached live research.
    "מה ", "מי ", "מתי", "איפה", "כמה", "איך", "למה", "האם", "תגיד לי", "ספר לי",
)


def _looks_like_question(text: str, lower: str) -> bool:
    """True if the user is ASKING for information (search), False if they're
    STATING information (tell/remember). Deterministic, no LLM call."""
    t = lower.strip()
    if t.endswith("?"):
        return True
    if any(t.startswith(p) for p in _TELL_PREFIXES):
        return False
    if any(t.startswith(q) or f" {q}" in f" {t}"[:24] for q in _QUESTION_WORDS):
        return True
    # default: a bare declarative sentence with no question marker is a statement
    return False


def _remember_fact(text: str, lower: str, eng) -> bool:
    """When the user explicitly tells GIL to remember a fact, store it —
    don't search the web for it."""
    tell = any(lower.strip().startswith(p) for p in
               ("remember", "note that", "keep in mind", "for the record",
                "just so you know", "fyi", "don't forget", "make a note",
                "take note", "save this"))
    if not tell:
        return False
    if not eng.creation_allowed():
        return False
    # strip the lead-in so we store the actual fact
    fact = text
    for p in ("remember that ", "remember ", "note that ", "keep in mind that ",
              "keep in mind ", "for the record ", "just so you know ", "fyi ",
              "don't forget that ", "don't forget ", "make a note that ",
              "make a note ", "take note that ", "take note ", "save this "):
        if lower.startswith(p):
            fact = text[len(p):]
            break
    try:
        from memory import remember
        remember(fact.strip(), mem_type="fact", source="user", importance=7)
    except Exception:
        pass
    msg = "Got it — I'll remember that."
    eng.window.add_chat_message(msg, "gil")
    eng.window.set_state("speaking", said=msg)
    eng._speak(msg)
    eng._last_spoke_at[0] = time.time() - 1.5
    eng._last_said[0] = msg
    eng.window.set_state("listening")
    log.info("stored user fact instead of searching: %r", fact[:60])
    return True


_ORDER = _re.compile(r"\b(order|buy|purchase|get me)\b|תזמין|להזמין|תקנה|לקנות|אני רוצה את", _re.I)


def _compare_order(text: str, lower: str, eng) -> bool:
    """"Order the cheapest one" right after a comparison: G.I.L. opens that
    shop, puts the offer in the cart, fills in the saved details and stops at
    the payment page (checkout.py). The card and the pay button are the user's."""
    import compare
    if not _ORDER.search(text) or len(text.split()) > 14:
        return False
    o = compare.chosen(text)
    if o is None:
        return False
    p = compare.last["result"]["plan"]
    he = p["lang"] == "he" or bool(_re.search("[֐-׿]", text))
    offer = {"seller": o["seller"], "name": o["name"], "price": compare._price(o, p), "url": o["url"]}

    def _run():
        import checkout, vigil
        eng.window.add_chat_message(
            f"על זה 🛒 פותח את {o['seller']} ומכין את ההזמנה עד דף התשלום." if he else
            f"On it 🛒 — opening {o['seller']} and getting the order to the payment page.", "gil")
        try:
            eng.window.set_working(True, label=f"ordering at {o['seller']}")
        except TypeError:
            eng.window.set_working(True)
        try:
            res = checkout.run(offer, vigil.pref("order_details") or {},
                               need=(p.get("need") or {}).get("summary", ""))
        except Exception:
            log.error("checkout failed", exc_info=True)
            res = {"ok": False, "state": "error", "why": "something went wrong on my side",
                   "url": o["url"], "trace": []}
        finally:
            eng.window.set_working(False)
        eng.window.add_chat_message(checkout.summary(res, offer, he), "gil")

    threading.Thread(target=_run, daemon=True, name="GIL-Checkout").start()
    return True


def _compare_shop(text: str, lower: str, eng) -> bool:
    """"Find data packages for Poland on lots of sites and compare prices" —
    shop around for real: many sites, every offer, one comparison with the
    best picks (compare.py). Live research would answer with one site's one
    offer, and this is the kind of task GIL gets most."""
    import compare
    if not compare.wants(text):
        return False
    log.info("fast-path: comparison for %r", text[:80])

    def _run():
        ack = compare.ack(text)
        eng.window.add_chat_message(ack, "gil")
        try:
            eng.window.set_working(True, label=text.strip().splitlines()[0][:120])
        except TypeError:
            eng.window.set_working(True)
        try:
            res = compare.run(text)
        except Exception:
            log.error("comparison failed", exc_info=True)
            res = {"ok": False, "why": "something went wrong on my side"}
        finally:
            eng.window.set_working(False)
        eng.window.add_chat_message(
            res["text"] + (f"\n\n{res['more']}" if res.get("more") else "") if res["ok"]
            else f"I couldn't put that comparison together — {res['why']}.", "gil")

    threading.Thread(target=_run, daemon=True, name="GIL-Compare").start()
    return True


def _research_fast(text: str, lower: str, eng) -> bool:
    """Force live research for time-sensitive questions — no stale answers.
    Also catches short follow-ups ("what players have they signed") by
    carrying the previous research topic as context.
    Crucially: only fires for QUESTIONS. When the user is TELLING GIL info
    (a statement), this returns False so GIL acknowledges/remembers instead
    of fruitlessly searching the web for something the user just told him."""
    if any(w in lower for w in _LIVE_EXCLUDE):
        return False
    if not eng.creation_allowed():
        return False
    # Statements are not search queries — let them fall through to the brain.
    if not _looks_like_question(text, lower):
        return False

    signal = any(s in lower for s in _LIVE_SIGNALS)
    query = text
    # follow-up to a recent research answer: pronouns + short question
    last_topic, last_at = getattr(eng, "_research_topic", (None, 0.0))
    followup = (last_topic and time.time() - last_at < 240
                and len(lower.split()) <= 10
                and any(f" {w} " in f" {lower} " or lower.startswith(w + " ")
                        for w in _FOLLOWUP_WORDS))
    if followup:
        query = f"{text} (regarding: {last_topic})"
    elif not signal:
        return False
    log.info("fast-path: live research for %r", query[:80])

    def _run(q=query):
        from ears import unmute
        ack = "Checking the latest on that right now."
        eng.window.set_state("speaking", said=ack)
        eng._speak(ack)
        eng._last_spoke_at[0] = time.time()
        eng._last_said[0] = ack
        try:
            eng.window.chat_show_typing()
        except Exception:
            pass
        import research as _rs
        chat_md, spoken = _rs.run(q)
        unmute()
        eng._research_topic = (q[:160], time.time())   # follow-up context
        eng.window.add_chat_message(chat_md, "gil")
        eng.window.set_state("speaking", said=spoken)
        eng._speak(spoken)
        eng._last_spoke_at[0] = time.time() - 1.5
        eng._last_said[0] = spoken
        eng.window.set_state("listening")

    threading.Thread(target=_run, daemon=True, name="GIL-ResearchFast").start()
    return True


def _auto_control(text: str, lower: str, eng) -> bool:
    """Stop a running autonomous loop, or toggle autonomous mode on/off."""
    import autonomous
    words = lower.replace(".", "").split()
    if autonomous.is_running(eng) and any(
            w in words for w in ("stop", "abort", "cancel", "halt", "enough")):
        autonomous.stop(eng)
        msg = "Stopping."
        eng.window.add_chat_message(msg, "gil")
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        return True
    if any(p in lower for p in ("autonomous off", "manual mode",
                                "turn off autonomous", "disable autonomous",
                                "ask me before", "stop working on your own")):
        autonomous.set_enabled(False)
        eng.window.add_chat_message(
            "Autonomous mode off — I'll do one step at a time and check with you.",
            "gil")
        eng.window.set_state("listening")
        return True
    if any(p in lower for p in ("autonomous on", "autonomous mode",
                                "enable autonomous", "work on your own",
                                "full auto")):
        autonomous.set_enabled(True)
        msg = "Autonomous mode on — give me a goal and I'll run it to completion."
        eng.window.add_chat_message(msg, "gil")
        eng.window.set_state("speaking", said=msg)
        eng._speak(msg)
        eng._last_spoke_at[0] = time.time() - 1.5
        return True
    return False


_HANDLERS = [
    _fix_confirm,        # pending error-fix yes/no — must win when armed
    _gesture_ask_confirm,  # yes/no to "turn on gesture detection?" while it waits
    _gestures_cmd,       # turn gestures on/off, gesture setup — before "stop" is read as the autonomous loop
    _auto_control,       # stop / toggle the autonomous loop
    _voice_toggle,
    _vigil_open,
    _undo_agent,
    _remember_fact,      # "remember that…" → store, never search
    _compare_order,      # "order the cheapest one" after a comparison — before a new one
    _compare_shop,       # "compare prices on lots of sites" — before one-fact research
    _research_fast,      # live facts before the brain can answer from memory
    _dev_mode_toggle,    # check first — very specific phrases
    _recap_confirm,
    _whatsapp,
    _gmail,
    _face_enroll,
    _face_query,
    _camera_status,
    _camera_open,
    _camera_close,
    _vision,
    _image_gen,
    _webgen,
    # Developer fast-paths (checked before LLM for zero-latency dev commands)
    _dev_git_status,
    _dev_git_push,
    _dev_git_pull,
    _dev_run_tests,
    _dev_docker_ps,
    # General fast-paths
    _fast_url,
    _mode,
    _youtube,
    _project_open,
    _study,
    _subject_autodetect,
]


def process(text: str, lower: str, eng) -> bool:
    """
    Try every fast-path in order.
    Returns True if one handled the request (caller should return immediately).
    """
    for handler in _HANDLERS:
        if handler(text, lower, eng):
            return True
    return False
