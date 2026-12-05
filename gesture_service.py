"""
gesture_service.py — Project G.I.L.

The one switch for hand gestures.

"gil turn on gestures" starts a camera process with no window (camera_viewer.py
--headless) and the GestureWatcher that turns what it sees into actions. While
that runs, G.I.L. keeps a small badge on screen (gesture_badge.py) so the user
always knows the camera is watching for gestures. Turning gestures off stops
both and removes the badge.

This module owns:
  * on / off, and keeping the camera process alive while gestures are on
  * the question G.I.L. asks when it starts ("turn on gesture detection?")
  * the live state the badge and the gesture setup (gesture_hub.py) show
  * "learning" — setup mode: gestures are recognised and shown, but not acted on
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import gesture_catalog
import gesture_platform
import gilplat
from logger import get as _get_log

log = _get_log("gesture.service")

ROOT = Path(__file__).parent
VIEWER = ROOT / "camera_viewer.py"

_TMP = Path(tempfile.gettempdir())
FRAME_FILE   = _TMP / "gil_cam_frame.jpg"
KILL_FILE    = _TMP / "gil_cam_kill.txt"
STATUS_FILE  = _TMP / "gil_gesture_status.json"
PREVIEW_FILE = _TMP / "gil_gesture_preview.jpg"
PREVIEW_FLAG = _TMP / "gil_gesture_preview.flag"
REC_CTL      = _TMP / "gil_gesture_record.json"     # the Hand check tells the camera process to log frames…
REC_OUT      = _TMP / "gil_gesture_record.jsonl"    # …and the camera process logs them here

ASK_SECONDS     = 90     # how long the startup question waits for an answer
LEARN_TTL       = 30      # setup must keep saying "still here" or learning ends
START_GRACE     = 25      # a fresh camera process gets this long to show a frame
RETRY_DELAY     = 2.0     # a camera process that quit at once (camera busy?) is retried after this
MAX_LAUNCHES    = 6       # per RESTART_WINDOW, then the camera is called unavailable
RESTART_WINDOW  = 120

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def viewer_alive() -> bool:
    """A camera process is writing frames right now (headless or windowed)."""
    try:
        return time.time() - FRAME_FILE.stat().st_mtime < 2.5
    except OSError:
        return False


def read_status() -> dict:
    return _read_json(STATUS_FILE)


def preview_bytes() -> bytes | None:
    """The newest annotated camera frame, if the setup is asking for one."""
    try:
        if time.time() - PREVIEW_FILE.stat().st_mtime < 2.0:
            return PREVIEW_FILE.read_bytes()
    except OSError:
        pass
    return None


def touch_preview() -> None:
    try:
        PREVIEW_FLAG.write_text("1")
    except OSError:
        pass


_REC_ID = re.compile(r"^[a-z_]{1,16}:\d{1,3}$")        # "fist:2" — a pose and which try it is


def _action_text(target: str, binding: dict | None) -> str:
    """What a gesture is about to do, in words for the badge: 'Opens Gmail', 'Volume up'…"""
    if target == "index_point":
        return "Cursor mode"
    fixed = {f["id"]: f for f in gesture_catalog.FIXED}.get(target)
    if fixed:
        return str(fixed.get("does", "")).rstrip(".")
    b = binding or {}
    kind, label = b.get("type", "builtin"), str(b.get("label") or "")
    if kind == "none":
        return ""
    if kind in ("open_url", "open_app"):
        return f"Opens {label}" if label else "Opens a link"
    return label


def record_summary(rec_id: str) -> dict:
    """How the camera read one recorded pose: frames seen, frames with a hand in
    them, and what each hand frame was classified as."""
    frames = hands = 0
    labels: dict[str, int] = {}
    try:
        with open(REC_OUT, "r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("id") != rec_id:
                    continue
                frames += 1
                if row.get("lm"):
                    hands += 1
                    key = row.get("label") or "unknown"
                    labels[key] = labels.get(key, 0) + 1
    except OSError:
        pass
    return {"frames": frames, "hands": hands, "labels": labels}


def _find_python() -> str:
    exe = sys.executable
    pyw = exe.replace("python.exe", "pythonw.exe")
    return pyw if pyw != exe and Path(pyw).exists() else exe


def _cannot_run() -> str:
    """'' when gestures can run here; otherwise what to tell the user."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.cannot_run()
    if getattr(sys, "frozen", False):
        return ("Hand gestures aren't included in the downloaded G.I.L. app yet — they only "
                "run from the full source install. Everything else works as normal.")
    missing = [m for m in ("cv2", "mediapipe") if importlib.util.find_spec(m) is None]
    if missing:
        return ("Gesture detection needs " + " and ".join(missing) +
                " — install with: python -m pip install opencv-python mediapipe")
    return ""


def has_camera() -> bool:
    """True unless Windows positively says there's no camera. A check that can't
    run counts as 'there is one' — better to ask once too often than never."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.has_camera()
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-PnpDevice -PresentOnly -Class Camera,Image -ErrorAction SilentlyContinue "
             "| Where-Object Status -eq 'OK' | Measure-Object).Count"],
            capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
        return int((r.stdout or "1").strip() or 1) > 0
    except Exception:
        return True


class GestureService:
    def __init__(self):
        self._lock = threading.RLock()
        self.window = None
        self.engine = None
        self._speak = None

        self._on = False
        self._implicit = False       # turned on by opening the camera window, not by the user
        self._watcher = None
        self._thread: threading.Thread | None = None
        self._popen: subprocess.Popen | None = None
        self._launched_at = 0.0
        self._launches: list[float] = []
        self._hold_off_until = 0.0
        self._error = ""

        self._learn_until = 0.0
        self._learn_started_it = False

        self._ask_until = 0.0
        self._badge = None

    # ── wiring ────────────────────────────────────────────────────────────────

    def attach(self, window=None, speak=None, engine=None) -> None:
        if window is not None:
            self.window = window
        if speak is not None:
            self._speak = speak
        if engine is not None:
            self.engine = engine

    def _extra_actions(self) -> dict:
        extra = {"gestures_off": self.stop}
        win = self.window
        if win is not None and hasattr(win, "after") and hasattr(win, "_open_chat_window"):
            extra["open_chat"] = lambda: win.after(0, win._open_chat_window)
        return extra

    def _ensure_watcher(self):
        from gestures import GestureWatcher
        if self._watcher is None:
            self._watcher = GestureWatcher(speak_fn=self._speak, extra_actions=self._extra_actions())
        self._watcher.start()
        return self._watcher

    # ── on / off ──────────────────────────────────────────────────────────────

    def is_on(self) -> bool:
        return self._on

    def start(self, implicit: bool = False) -> str:
        """Turn gesture detection on. Returns what to tell the user."""
        with self._lock:
            if self._on:
                if not implicit:
                    self._implicit = False       # asked for by name now: opening/closing the camera won't end it
                return "Gesture detection is already on."
            problem = _cannot_run()
            if problem:
                self._error = problem
                return problem
            self._on = True
            self._implicit = implicit
            self._error = ""
            self._launches.clear()
            self._launched_at = 0.0          # a launch from before the last "off" must not delay this one
            if not viewer_alive():
                try:
                    STATUS_FILE.unlink(missing_ok=True)
                except OSError:
                    pass
            self._ensure_watcher()
            self._thread = threading.Thread(target=self._supervise, daemon=True,
                                            name="GIL-GestureService")
            self._thread.start()
            self._show_badge()
        log.info("gestures on (implicit=%s)", implicit)
        return "Gesture detection is on."

    def stop(self) -> str:
        with self._lock:
            if not self._on:
                return "Gesture detection is already off."
            self._on = False
            self._implicit = False
            self._learn_until = 0.0
            self._learn_started_it = False
            if self._watcher is not None:
                self._watcher.learning = False
                self._watcher.stop()
                self._watcher = None
            self._kill_headless()
            self._hide_badge()
        log.info("gestures off")
        return "Gesture detection is off."

    def camera_window_closed(self) -> None:
        """The 'G.I.L. Vision' window was closed. Gestures that were only on
        because the window was open end with it; ones the user asked for stay."""
        if self._on and self._implicit:
            self.stop()

    def note_window_launch(self, seconds: float = 20.0) -> None:
        """The camera window is about to replace the headless viewer — don't race it."""
        self._hold_off_until = time.time() + seconds

    # ── the camera process ────────────────────────────────────────────────────

    def _launch_viewer(self) -> None:
        try:
            KILL_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        plat = gesture_platform.backend()
        if plat is not None:                         # a Mac: the app starts itself again as the camera process
            prepare = getattr(plat, "before_launch", None)
            if prepare is not None:
                try:
                    prepare()                        # (the camera question is asked from here, not from the helper)
                except Exception:
                    log.warning("preparing the camera failed", exc_info=True)
            cmd, cwd = plat.viewer_command(os.getpid()), plat.viewer_cwd()
        else:
            cmd, cwd = [_find_python(), str(VIEWER), "--headless", "--parent", str(os.getpid())], str(ROOT)
        self._popen = subprocess.Popen(
            cmd, cwd=cwd, creationflags=_NO_WINDOW, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._launched_at = time.time()
        self._launches.append(self._launched_at)
        log.info("camera process started (pid %s)", self._popen.pid)

    def _kill_headless(self) -> None:
        status = read_status()
        ours = self._popen is not None and self._popen.poll() is None
        if not ours and not (status.get("headless") and viewer_alive()):
            return                                   # a camera WINDOW the user opened stays open
        try:
            KILL_FILE.write_text("kill")
        except OSError:
            pass
        deadline = time.time() + 2.5
        while time.time() < deadline:
            if (self._popen is None or self._popen.poll() is not None) and not viewer_alive():
                break
            time.sleep(0.1)
        if self._popen is not None and self._popen.poll() is None:
            self._popen.terminate()
        self._popen = None
        for f in (KILL_FILE, FRAME_FILE, PREVIEW_FILE):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass

    def _supervise(self) -> None:
        """While gestures are on: keep the camera process alive, end setup mode
        that was abandoned, and retire the startup question."""
        me = threading.current_thread()
        # `self._thread is me`: turning gestures off and straight back on starts a new
        # supervisor — the old one must end, or two of them would launch cameras.
        while self._on and self._thread is me:
            time.sleep(1.0)
            if not (self._on and self._thread is me):
                break
            try:
                self._tick()
            except Exception:
                log.warning("gesture supervisor tick failed", exc_info=True)

    def _tick(self) -> None:
        now = time.time()
        w = self._watcher
        if w is not None:
            w.learning = now < self._learn_until
        if self._learn_started_it and now >= self._learn_until:
            self._learn_started_it = False           # setup was closed without finishing
            self.stop()
            return
        if self._ask_until and now >= self._ask_until:
            self._clear_ask()

        if viewer_alive():
            status = read_status()
            self._error = status.get("msg", "") if status.get("phase") == "error" else ""
            return
        # Everything from here decides whether to start a camera process, so it runs under the
        # lock stop() holds: a tick that began before "off" must not start one after it.
        with self._lock:
            if not self._on or now < self._hold_off_until:
                return
            p = self._popen
            if p is not None and p.poll() is None:
                if now - self._launched_at < START_GRACE:
                    return                           # still starting up
                if self._waiting_for_user():
                    return                           # on a Mac: the camera box is on screen — give the person time
                log.warning("camera process sent no pictures for %ds — restarting it", START_GRACE)
                try:
                    p.terminate()                    # alive but stuck: don't leave it holding the camera
                except OSError:
                    pass
                self._popen = None
            elif p is not None and now - self._launched_at < RETRY_DELAY:
                return                               # it quit at once — give the camera a moment
            status = read_status()
            recent = [t for t in self._launches if now - t < RESTART_WINDOW]
            if len(recent) >= MAX_LAUNCHES:
                self._error = (status.get("msg") if status.get("phase") == "error" and status.get("msg")
                               else "The camera keeps stopping — is another app using it?")
                if now - self._launched_at < 60:
                    return                           # try again once a minute
            self._launch_viewer()

    @staticmethod
    def _waiting_for_user() -> bool:
        """The camera process says it is waiting for the user (macOS asking for camera access)."""
        st = read_status()
        return st.get("phase") == "permission" and time.time() - float(st.get("ts") or 0) < 5.0

    # ── what the screen shows ─────────────────────────────────────────────────

    def snapshot(self) -> dict:
        w = self._watcher.snapshot() if self._watcher is not None else {}
        status = read_status()
        if not self._on:
            phase, message = "off", "Gestures are off"
        elif self._error:
            phase, message = "error", self._error
        elif w.get("fresh"):
            phase, message = "ready", "Gestures on"
        else:
            phase, message = "starting", status.get("msg") or "Starting the camera…"
        # a Mac's camera process says so when it is waiting for the person to answer macOS's camera question
        asking = bool(self._on and status.get("phase") == "permission" and time.time() - float(status.get("ts") or 0) < 6.0)
        gid = w.get("gesture")
        tid = w.get("target")                       # what's being scanned — a gesture that acts, or a two-hand one
        names = {g["id"]: g["name"] for g in gesture_catalog.GESTURES}
        names.update({f["id"]: f["name"] for f in gesture_catalog.FIXED})
        binds = gesture_catalog.bindings()
        binding = binds.get(tid) if tid else None
        last = dict(w.get("last") or {"gesture": None, "text": "", "ts": 0.0})
        last["name"] = names.get(last.get("gesture"), "")
        return {
            "on": self._on, "phase": phase, "message": message, "needs_permission": asking,
            "hand": bool(w.get("hand")), "gesture": gid,
            "gesture_name": names.get(gid, ""),
            "target": tid, "target_name": names.get(tid, ""),
            "state": w.get("state", "idle"),
            "action": (binding or {}).get("label", "") if tid else "",
            "action_text": _action_text(tid, binding) if tid else "",
            "progress": float(w.get("progress") or 0.0),
            "need": float(w.get("need") or 0.0),
            "moving": bool(w.get("moving")),
            "mode": w.get("mode", "command"), "pinching": bool(w.get("pinching")),
            "last": last,
            "learning": time.time() < self._learn_until,
            "asking": time.time() < self._ask_until,
            "camera_window": bool(status and not status.get("headless", True) and viewer_alive()),
        }

    def _show_badge(self) -> None:
        win = self.window
        if win is None:
            return
        if gilplat.IS_MAC:        # the Mac's sign is drawn by mac/overlay.py, from the menu-bar app's timer
            return
        def _make():
            try:
                import gesture_badge
                if self._badge is None or not self._badge.alive():
                    self._badge = gesture_badge.GestureBadge(win, self)
                self._badge.show_status()
            except Exception:
                log.warning("gesture badge failed", exc_info=True)
        try:
            win.after(0, _make)
        except Exception:
            log.warning("couldn't schedule the gesture badge", exc_info=True)

    def _hide_badge(self) -> None:
        win, badge = self.window, self._badge
        if win is None or badge is None:
            return
        try:
            win.after(0, badge.close)
        except Exception:
            pass
        self._badge = None

    # ── setup mode ────────────────────────────────────────────────────────────

    def begin_setup(self) -> str:
        """The setup page opened: make sure the camera is on, and watch without acting."""
        with self._lock:
            started = False
            if not self._on:
                msg = self.start(implicit=True)
                if not self._on:
                    return msg
                started = True
            self._learn_started_it = self._learn_started_it or started
            self._learn_until = time.time() + LEARN_TTL
            if self._watcher is not None:
                self._watcher.learning = True
        return "ok"

    def keep_learning(self) -> None:
        if time.time() < self._learn_until:
            self._learn_until = time.time() + LEARN_TTL

    def end_setup(self, keep_on: bool) -> None:
        with self._lock:
            self._learn_until = 0.0
            if self._watcher is not None:
                self._watcher.learning = False
            was = self._learn_started_it
            self._learn_started_it = False
            if keep_on:
                self._implicit = False
        if was and not keep_on:
            self.stop()

    # ── the actions, run on request ───────────────────────────────────────────

    def test(self, gesture_id: str) -> tuple[bool, str]:
        """Run a gesture's action now, as its 'Test' button does."""
        from gestures import GestureWatcher
        w = self._watcher or GestureWatcher(speak_fn=None, extra_actions=self._extra_actions())
        return w.run_binding(gesture_id)

    # ── the Hand check: log what the camera sees for a few seconds ───────────

    def record(self, rec_id: str, seconds: float = 3.0) -> bool:
        """Ask the camera process to log every frame for `seconds`. False if it
        isn't running (nothing to record) or the id isn't a pose id."""
        if not _REC_ID.match(str(rec_id)) or not self._on or not viewer_alive():
            return False
        now = time.time()
        try:
            REC_CTL.write_text(json.dumps({"id": rec_id, "until": now + max(1.0, min(6.0, float(seconds)))}))
        except OSError:
            return False
        return True

    def record_reset(self) -> None:
        for f in (REC_CTL, REC_OUT):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass

    def unavailable(self) -> str:
        """'' when gestures can run on this install; otherwise why not, in words for the user."""
        return _cannot_run()

    def open_hub(self, setup: bool = False) -> bool:
        problem = _cannot_run()
        if problem:                      # no camera tools here: say so, don't open a setup that can't work
            self._chat(problem)
            win = self.window
            if win is not None and hasattr(win, "show_window"):
                try:
                    win.after(0, win.show_window)      # the message is in the chat — make sure it's seen
                except Exception:
                    pass
            return False
        import gesture_hub
        return gesture_hub.open_window(setup=setup)

    # ── the question G.I.L. asks when it starts ───────────────────────────────

    def _say(self, text: str) -> None:
        eng = self.engine
        if eng is not None:
            try:
                eng.window.set_state("speaking", said=text)
                eng._speak(text)
                eng._last_spoke_at[0] = time.time() - 1.5
                eng._last_said[0] = text
                eng.window.set_state("listening")
            except Exception:
                log.debug("gesture service couldn't speak", exc_info=True)
        elif self._speak:
            try:
                self._speak(text)
            except Exception:
                pass

    def _chat(self, text: str) -> None:
        try:
            if self.window is not None:
                self.window.add_chat_message(text, "gil")
        except Exception:
            log.debug("gesture service couldn't post to the chat", exc_info=True)

    def tell(self, text: str, speak: bool = True) -> None:
        self._chat(text)
        if speak:
            self._say(text)

    def on_startup(self) -> None:
        """G.I.L. just started. Do what the user chose: turn gestures on, leave
        them off, or ask."""
        mode = gesture_catalog.prefs()["startup"]
        if mode == "off" or self._on:
            return
        if mode == "on":
            msg = self.start()
            if self._on:
                self._chat("Gesture detection is on — you'll see the badge on your screen. "
                           "Say “turn off gestures” to stop it.")
            else:
                self._chat(msg)
            return
        threading.Thread(target=self._ask, daemon=True, name="GIL-GestureAsk").start()

    def _ask(self) -> None:
        if _cannot_run() or not has_camera():
            return
        try:                                          # let the greeting finish first
            from voice import is_speaking
            for _ in range(40):
                if not is_speaking():
                    break
                time.sleep(0.5)
        except Exception:
            time.sleep(4)
        if self._on:
            return
        self._ask_until = time.time() + ASK_SECONDS
        if self.engine is not None:
            self.engine._pending_gesture_ask = self._ask_until
        self._chat("Want me to turn on gesture detection? You'd control volume, media, "
                   "and your favourite sites with your hands. Say yes, always, or not now.")
        self._say("Want me to turn on gesture detection?")
        self._show_badge_ask()

    def _show_badge_ask(self) -> None:
        win = self.window
        if win is None:
            return
        if gilplat.IS_MAC:        # the question is asked in the chat and out loud; the Mac sign shows "asking"
            return
        def _make():
            try:
                import gesture_badge
                if self._badge is None or not self._badge.alive():
                    self._badge = gesture_badge.GestureBadge(win, self)
                self._badge.show_ask()
            except Exception:
                log.warning("gesture badge failed", exc_info=True)
        try:
            win.after(0, _make)
        except Exception:
            pass

    def _clear_ask(self) -> None:
        self._ask_until = 0.0
        if self.engine is not None:
            self.engine._pending_gesture_ask = 0.0
        if not self._on:
            self._hide_badge()
        elif self._badge is not None:
            try:
                self.window.after(0, self._badge.show_status)
            except Exception:
                pass

    def answer_ask(self, choice: str) -> str:
        """The user's answer to the startup question: yes / always / no / never."""
        was_asking = time.time() < self._ask_until
        self._clear_ask()
        if choice in ("yes", "always"):
            if choice == "always":
                gesture_catalog.set_pref("startup", "on")
            msg = self.start()
            if not self._on:
                return msg
            first = not gesture_catalog.prefs()["setup_done"]
            out = ("Gesture detection is on — look for the badge on your screen." +
                   (" Always on from now on." if choice == "always" else ""))
            if first:
                out += " Let's choose what each gesture does."
                threading.Timer(1.0, lambda: self.open_hub(setup=True)).start()
            return out
        if choice == "never":
            gesture_catalog.set_pref("startup", "off")
            return ("Okay, I won't ask again. Say “turn on gestures” whenever you want them, "
                    "or change it in gesture settings.")
        if was_asking or choice == "no":
            return "Okay. I'll ask again next time — say “never ask about gestures” to stop that."
        return ""


_service: GestureService | None = None
_service_lock = threading.Lock()


def get() -> GestureService:
    global _service
    with _service_lock:
        if _service is None:
            _service = GestureService()
        return _service
