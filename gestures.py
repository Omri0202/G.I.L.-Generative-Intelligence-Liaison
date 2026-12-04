"""
gestures.py -- Project G.I.L.
Real-time hand gesture action bridge.

What each gesture does is chosen in the gesture setup (gesture_hub.py) and
stored by gesture_catalog.py; this watcher re-reads it every 5 s, so a change
applies without a restart. Writes result text to RESULT_FILE so the camera
window can show it.

Action types:
  builtin  -- one of the quick actions in gesture_catalog.QUICK
  open_app -- target = app name or app link (opened by G.I.L.'s app launcher)
  open_url -- target = web link, opened in the browser profile the user is
              signed in with (gesture_links.py)
  none     -- the gesture does nothing

Two-hand combos (always active, not configurable):
  fist + fist            -- lock screen
  thumbs_up + thumbs_up  -- volume to 100%
  open_hand + open_hand  -- show desktop (Win+D)
"""

import json
import os
import time
import threading
import tempfile
import ctypes
from datetime import datetime
from pathlib import Path

import gesture_catalog
import gesture_platform
import gesture_scan

GESTURE_FILE        = Path(tempfile.gettempdir()) / "gil_gesture_state.json"
RESULT_FILE         = Path(tempfile.gettempdir()) / "gil_gesture_result.json"

# Kept for callers that still import it; the bindings now live in gesture_catalog.
_DEFAULT_CONFIG = gesture_catalog.DEFAULT_BINDINGS

_config      = dict(_DEFAULT_CONFIG)
_prefs       = dict(gesture_catalog.DEFAULT_PREFS)
_config_lock = threading.Lock()


def _load_config():
    """Pick up the user's current choices. Cheap: gesture_catalog caches by file time."""
    global _config, _prefs
    try:
        state = gesture_catalog.load()
        with _config_lock:
            _config = state["bindings"]
            _prefs  = state["prefs"]
    except Exception:
        pass


_load_config()

# ── Scanning: how a shape becomes an action ──────────────────────────────────
# See gesture_scan.py. A gesture must be held steady for its scan time (hold pace
# from the user's setting) before it runs; one action at a time; no repeats until the
# hand has really moved on.
_X_LO, _X_HI   = 0.12, 0.88
_Y_LO, _Y_HI   = 0.04, 0.82

GOODBYE_SECONDS = 1.6   # how long the badge says "Gestures off" before gesture mode closes
CURSOR_IDLE = 8.0      # seconds in cursor mode without pointing before it switches itself off

def _remap(v, lo, hi):
    return max(0.0, min(1.0, (v - lo) / (hi - lo)))


class GestureWatcher:
    def __init__(self, speak_fn=None, extra_actions=None):
        self._speak    = speak_fn
        #: name → callable, for quick actions only the host app can do (open the chat…)
        self._extra    = dict(extra_actions or {})
        self._running  = False
        self._thread   = None

        # What the on-screen badge and the gesture hub show, live.
        self.learning     = False     # setup: watch gestures, but don't act on them
        self._hand        = False
        self._gesture     = None
        self._gesture2    = None
        self._seen_wall   = 0.0       # when a new camera frame last arrived
        self._last_fired  = {"gesture": None, "text": "", "ts": 0.0}

        self._scan         = gesture_scan.Scan()
        self._last_ts      = 0.0
        self._last_config_reload = 0.0

        self._mode         = "command"
        self._cur_x        = 0.5
        self._cur_y        = 0.5
        self._pinch_held   = False
        self._pinch_breaks = 0

        self._drag_x0  = 0.5
        self._drag_y0  = 0.5
        self._drag_cx0 = 0.5
        self._drag_cy0 = 0.5
        self._drag_moved    = 0.0
        self._mousedown_at  = 0.0
        self._pinch_raw_count = 0
        self._in_pinch      = False

        self._prev_raw_x = 0.5
        self._prev_raw_y = 0.5

        self._pointing        = False     # cursor mode: the hand is pointing, so the pointer follows it
        self._last_pointing   = 0.0       # cursor mode: when it last was
        self._cursor_active   = 0.0       # cursor mode: when the hand last pointed or pinched

        self._muted = False

        plat = gesture_platform.backend()
        if plat is not None:                     # a Mac: screen size in points (what pointer events use)
            self._screen_w, self._screen_h = plat.screen_size()
        else:
            user32         = ctypes.windll.user32
            self._screen_w = user32.GetSystemMetrics(0)
            self._screen_h = user32.GetSystemMetrics(1)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread  = threading.Thread(
            target=self._loop, daemon=True, name="GIL-GestureWatch"
        )
        self._thread.start()
        print("[G.I.L. GESTURE] Watcher started.")

    # ── What the screen shows ─────────────────────────────────────────────────

    def _need(self, gesture) -> float:
        """Seconds a gesture is scanned before it runs, after the user's pace setting."""
        return gesture_scan.hold_seconds(gesture, gesture_catalog.hold_scale())

    def _target(self, label):
        """The gesture the scan is judging, as the user would name it; None if it isn't one that acts."""
        if label in gesture_scan.HOLD_SECONDS:
            return label
        return None

    def snapshot(self) -> dict:
        """The watcher's live state, for the badge and the hub. Safe from any thread."""
        now = time.time()
        fresh = (now - self._seen_wall) < 1.5
        hand = self._hand and fresh
        sc = self._scan
        label = sc.label if hand else None
        target = self._target(label) if self._mode == "command" else None
        progress, state = 0.0, "idle"
        if hand or (fresh and sc.last_hand > now - 1.0):
            if self._mode == "cursor":
                state = "cursor"
            elif sc.settling(now):
                state = "settling"
            elif target is None:
                state = "unsure"
            else:
                progress = sc.progress(now, self._need(target))
                if sc.fired == sc.label:
                    state = "done"
                elif sc.locked(now):
                    state, progress = "paused", 0.0
                else:
                    state = "scanning"
        return {
            "running":  self._running,
            "fresh":    fresh,
            "hand":     hand,
            "gesture":  self._gesture if hand else None,
            "gesture2": self._gesture2 if hand else None,
            "target":   target,
            "state":    state,
            "progress": progress,
            "need":     self._need(target) if target else 0.0,
            "moving":   bool(self._mode == "cursor" and self._pointing),
            "mode":     self._mode,
            "pinching": self._pinch_held or self._in_pinch,
            "last":     dict(self._last_fired),
        }

    def stop(self):
        self._running         = False
        self._hand            = False
        self._mode            = "command"
        self._in_pinch        = False
        self._pinch_raw_count = 0
        self._pointing        = False
        self._scan.reset()
        if self._pinch_held:
            try:
                plat = gesture_platform.backend()
                if plat is not None:
                    plat.pointer().mouseUp()
                else:
                    import pyautogui
                    pyautogui.mouseUp()
            except Exception:
                pass
            self._pinch_held = False
        print("[G.I.L. GESTURE] Watcher stopped.")

    # ── Polling loop ──────────────────────────────────────────────────────────

    def _binding(self, gesture) -> dict:
        with _config_lock:
            return dict(_config.get(gesture, _DEFAULT_CONFIG.get(gesture, {})))

    def _enter_cursor(self, pyautogui, now, raw_x, raw_y):
        self._mode            = "cursor"
        self._pointing        = False
        self._cursor_active   = now
        self._last_pointing   = now
        self._pinch_raw_count = 0
        self._in_pinch        = False
        self._cur_x, self._cur_y = _remap(raw_x, _X_LO, _X_HI), _remap(raw_y, _Y_LO, _Y_HI)
        try:                                   # start from where the pointer is — no jump
            px, py = pyautogui.position()
            self._cur_x, self._cur_y = px / max(1, self._screen_w), py / max(1, self._screen_h)
        except Exception:
            pass
        self._last_fired = {"gesture": "index_point", "text": "Cursor on", "ts": now}
        self._say("Cursor on.")
        self._write_result("Cursor on")
        print("[G.I.L. GESTURE] Entered cursor mode.")

    def _leave_cursor(self, pyautogui, why, now):
        if self._pinch_held:
            self._pinch_held = False
            if pyautogui:
                pyautogui.mouseUp()
        self._pinch_breaks    = 0
        self._drag_moved      = 0.0
        self._in_pinch        = False
        self._pinch_raw_count = 0
        self._pointing        = False
        self._mode            = "command"
        self._scan.fire(now)               # whatever the hand is doing now has been seen — it can't run a command on the way out
        self._say("Cursor off.")
        self._write_result(why)
        print("[G.I.L. GESTURE] Left cursor mode: " + why)

    def _loop(self):
        plat = gesture_platform.backend()
        if plat is not None:                     # a Mac: the same calls, made through Quartz
            pyautogui = plat.pointer()
        else:
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                pyautogui.PAUSE    = 0.0
            except ImportError:
                pyautogui = None

        while self._running:
            time.sleep(0.033)

            # Hot-reload config every 5 s
            now_t = time.time()
            if now_t - self._last_config_reload > 5.0:
                _load_config()
                self._last_config_reload = now_t

            state = self._read_state()
            if state is None:
                continue

            self._frame(state, time.time(), pyautogui)

    def _frame(self, state, now, pyautogui):
        """One camera frame: judge what the hand is doing and act on it."""
        ts           = state.get("ts", 0.0)
        gesture      = state.get("gesture")
        gesture2     = state.get("gesture2")
        raw_x        = float(state.get("x", 0.5))
        raw_y        = float(state.get("y", 0.5))
        hand_visible = bool(state.get("hand", gesture is not None))

        if ts <= self._last_ts:
            return
        self._last_ts   = ts
        self._seen_wall = now
        self._hand      = hand_visible and gesture is not None
        self._gesture   = gesture
        self._gesture2  = gesture2

        # What the hand is doing is judged over time, not frame by frame (gesture_scan.py).
        # Two hands in command mode mean a two-hand gesture or nothing.
        label = gesture
        if self._mode == "command" and gesture2:
            label = gesture_scan.combo_id(gesture, gesture2)
        sc = self._scan
        sc.feed(now, label, hand=hand_visible, pos=(raw_x, raw_y))

        # Setup: the person is trying gestures out. Show what's seen, do nothing.
        if self.learning:
            return

        # ── Cursor mode: the pointer only follows a hand that is pointing ──
        if self._mode == "cursor":
            # needs the pointing shape right now, not just a moment ago: a hand that drops
            # the shape stops steering at once instead of coasting on
            pointing = (hand_visible and gesture == "index_point"
                        and sc.label == "index_point" and not sc.settling(now))
            if pointing:
                self._last_pointing = now
            # a pinch is a click only when it comes out of pointing (or is already underway):
            # a hand closing into a fist passes through "pinch" on the way and must not click
            pinch_now = gesture == "pinch" and (self._in_pinch or self._pinch_held
                                                or now - self._last_pointing <= 0.7)
            pinching = pinch_now or self._pinch_held or self._in_pinch
            self._pointing = pointing
            if pointing or pinching:
                self._cursor_active = now

            mx = _remap(raw_x, _X_LO, _X_HI)
            my = _remap(raw_y, _Y_LO, _Y_HI)
            _vel = ((raw_x - self._prev_raw_x)**2 + (raw_y - self._prev_raw_y)**2) ** 0.5
            self._prev_raw_x = raw_x
            self._prev_raw_y = raw_y

            if hand_visible:
                moved = False
                if self._pinch_held:
                    dx = mx - self._drag_x0
                    dy = my - self._drag_y0
                    target_x = self._drag_cx0 + dx
                    target_y = self._drag_cy0 + dy
                    self._cur_x = 0.35 * target_x + 0.65 * self._cur_x
                    self._cur_y = 0.35 * target_y + 0.65 * self._cur_y
                    self._drag_moved = max(self._drag_moved, (dx**2 + dy**2) ** 0.5)
                    moved = True
                elif self._in_pinch or pinch_now:
                    pass
                elif pointing:
                    _DEAD = 0.007
                    if _vel > _DEAD:
                        _ema = min(0.72, 0.18 + _vel * 10.0)
                        self._cur_x = _ema * mx + (1 - _ema) * self._cur_x
                        self._cur_y = _ema * my + (1 - _ema) * self._cur_y
                    moved = True
                # any other hand shape: the pointer stays put, so a hand that's just
                # resting or waving can't push it around — and the real mouse stays usable
                if moved and pyautogui:
                    pyautogui.moveTo(max(0, min(self._screen_w - 1, int(self._cur_x * self._screen_w))),
                                     max(0, min(self._screen_h - 1, int(self._cur_y * self._screen_h))))

            if pinch_now:
                self._pinch_raw_count += 1
                self._pinch_breaks     = 0
                if self._pinch_raw_count >= 4:               # ~0.15 s of a steady pinch (the camera runs ~25 fps)
                    self._in_pinch = True
                if self._pinch_raw_count >= 12 and not self._pinch_held:
                    self._in_pinch     = False
                    self._pinch_held   = True
                    self._mousedown_at = now
                    self._drag_moved   = 0.0
                    self._drag_x0  = mx
                    self._drag_y0  = my
                    self._drag_cx0 = self._cur_x
                    self._drag_cy0 = self._cur_y
                    if pyautogui:
                        pyautogui.mouseDown()
            else:
                if self._in_pinch and not self._pinch_held:
                    self._in_pinch        = False
                    self._pinch_raw_count = 0
                    if pyautogui:
                        pyautogui.click()
                elif self._pinch_held:
                    self._pinch_breaks += 1
                    if self._pinch_breaks >= 4:
                        self._pinch_held   = False
                        self._pinch_breaks = 0
                        self._drag_moved   = 0.0
                        self._in_pinch        = False     # the drag is over: a click must not follow it
                        self._pinch_raw_count = 0
                        if pyautogui:
                            pyautogui.mouseUp()
                else:
                    self._pinch_raw_count = 0

            if (sc.label == "peace" and not self._pinch_held
                    and sc.ready(now, self._need("peace_cursor"))):
                sc.fire(now, pause=0.8)                 # once per peace, not once every few seconds
                if pyautogui and hand_visible:
                    pyautogui.rightClick()
                self._write_result("Right click")
                print("[G.I.L. GESTURE] Right click")
            elif sc.label == "fist" and sc.ready(now, self._need("fist_cursor")):
                self._leave_cursor(pyautogui, "Cursor off", now)
            elif now - self._cursor_active > CURSOR_IDLE:
                self._leave_cursor(pyautogui, "Cursor off — you stopped pointing", now)
            return

        # ── Command mode ──
        target = self._target(label)
        if target is None:                              # no gesture, or one with no job here (pinch)
            return

        if target == "index_point":                     # starting the cursor is deliberate too
            if sc.ready(now, self._need("index_point")):
                sc.fire(now, pause=0.0)
                self._enter_cursor(pyautogui, now, raw_x, raw_y)
            return

        combo = target in gesture_scan.COMBOS.values()
        repeat = None
        if not combo:
            cfg = self._binding(target)
            if cfg.get("type") == "none":               # set to do nothing: nothing to scan for
                return
            if cfg.get("type", "builtin") == "builtin":
                repeat = gesture_scan.REPEATABLE.get(cfg.get("action"))
        if not sc.ready(now, self._need(target), repeat):
            return

        sc.fire(now)                                    # one thing at a time
        threading.Thread(
            target=self._execute_combo if combo else self._execute, args=(target,),
            daemon=True, name="GIL-Gesture-" + target
        ).start()

    # ── Action dispatch ───────────────────────────────────────────────────────

    def _execute(self, gesture):
        print("[G.I.L. GESTURE] Action: " + gesture)
        with _config_lock:
            cfg = dict(_config.get(gesture, _DEFAULT_CONFIG.get(gesture, {})))

        action_type = cfg.get("type", "builtin")
        action      = cfg.get("action", "")
        target      = cfg.get("target", "")
        label       = cfg.get("label", gesture)

        if action_type == "none":
            return
        # say what's happening the moment it starts, so the badge never lags behind the action
        said = f"Opening {label}" if action_type in ("open_url", "open_app") and label else (label or gesture)
        self._last_fired = {"gesture": gesture, "text": said, "ts": time.time()}
        if action_type == "open_url" and target:
            self._open_url(target, label)
        elif action_type == "open_app" and target:
            self._open_app(target, label)
        else:
            self._execute_builtin(action)

    def run_binding(self, gesture):
        """Run a gesture's action now (the 'Test' button). Returns what happened."""
        _load_config()
        with _config_lock:
            cfg = dict(_config.get(gesture, {}))
            prefs = dict(_prefs)
        kind = cfg.get("type", "builtin")
        if kind == "none":
            return True, "That gesture is set to do nothing."
        if kind in ("open_url", "open_app"):
            import gesture_links
            return gesture_links.open_binding(cfg, prefs)
        if cfg.get("action") == "gestures_off":          # testing it must not end the setup you're in
            return True, "This turns gesture mode off — not run during a test."
        self._execute_builtin(cfg.get("action", ""))
        return True, "Done — " + str(cfg.get("label") or cfg.get("action"))

    def _report(self, result):
        """Show what an action did (a Mac backend returns (ok, message))."""
        if not result:
            return
        ok, msg = result
        self._say(msg)
        self._write_result(msg)

    def _execute_builtin(self, action):
        plat = gesture_platform.backend()
        if plat is not None:                     # a Mac: its own actions, same quick-action names
            if action == "gestures_off":
                self._gestures_off()
            else:
                self._report(plat.run_quick(action))
            return
        try:
            import pyautogui
        except ImportError:
            pyautogui = None

        if action == "volume_up":
            self._adjust_volume(+10)
        elif action == "volume_down":
            self._adjust_volume(-10)
        elif action == "screenshot":
            self._screenshot(pyautogui)
        elif action == "mute_toggle":
            self._muted = not self._muted
            if pyautogui:
                pyautogui.press("volumemute")
            msg = "Muted." if self._muted else "Unmuted."
            self._say(msg)
            self._write_result(msg)
        elif action == "next_track":
            if pyautogui:
                pyautogui.press("nexttrack")
            self._write_result("Next track")
        elif action == "prev_track":
            if pyautogui:
                pyautogui.press("prevtrack")
            self._write_result("Prev track")
        elif action == "announce":
            self._say("Gesture mode active.")
            self._write_result("Mode: Active")
        elif action == "dnd_toggle":
            self._toggle_dnd()
        elif action == "play_pause":
            if pyautogui:
                pyautogui.press("playpause")
            self._write_result("Play / pause")
        elif action == "show_desktop":
            self._show_desktop()
        elif action == "lock_screen":
            self._lock_screen()
        elif action == "gestures_off":
            self._gestures_off()
        elif action == "open_chat":
            fn = self._extra.get("open_chat")
            if fn:
                try:
                    fn()
                    self._write_result("Chat opened")
                except Exception as exc:
                    print("[G.I.L. GESTURE] Open chat failed: " + str(exc))

    def _open_url(self, url, label=""):
        import gesture_links
        with _config_lock:
            prefs = dict(_prefs)
        ok, why = gesture_links.open_url(url, prefs.get("browser", "default"),
                                         prefs.get("profile", ""))
        msg = f"Opening {label or url[:30]}" if ok else why
        self._say(msg)
        self._write_result(msg)

    def _open_app(self, app_name, label=""):
        import gesture_links
        ok, why = gesture_links.open_app(app_name)
        msg = f"Opening {label or app_name}" if ok else why
        self._say(msg)
        self._write_result(msg)

    def _screenshot(self, pyautogui):
        try:
            pics = os.path.join(os.path.expanduser("~"), "Pictures")
            os.makedirs(pics, exist_ok=True)
            fname = "GIL_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png"
            path  = os.path.join(pics, fname)
            img   = None
            try:
                from PIL import ImageGrab
                img = ImageGrab.grab()
            except Exception:
                pass
            if img is None and pyautogui:
                img = pyautogui.screenshot()
            if img is None:
                raise RuntimeError("No screenshot backend available (PIL/pyautogui).")
            img.save(path)
            print("[G.I.L. GESTURE] Screenshot: " + path)
            self._say("Screenshot saved.")
            self._write_result("Screenshot saved")
            self._toast_screenshot(path)
        except Exception as exc:
            print("[G.I.L. GESTURE] Screenshot failed: " + str(exc))
            self._say("Screenshot failed.")
            self._write_result("Screenshot failed")

    def _toast_screenshot(self, path):
        """Windows toast notification — click opens the screenshot."""
        try:
            import subprocess
            uri = Path(path).as_uri()   # file:///C:/Users/.../GIL_xxx.png
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager,"
                "Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
                "[Windows.Data.Xml.Dom.XmlDocument,"
                "Windows.Data.Xml.Dom,ContentType=WindowsRuntime]|Out-Null;"
                "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
                f"$x.LoadXml('<toast activationType=\"protocol\" launch=\"{uri}\">"
                "<visual><binding template=\"ToastGeneric\">"
                "<text>G.I.L. Screenshot</text>"
                "<text>Saved to Pictures — click to open</text>"
                "</binding></visual></toast>');"
                "$t=New-Object Windows.UI.Notifications.ToastNotification $x;"
                "[Windows.UI.Notifications.ToastNotificationManager]"
                "::CreateToastNotifier('G.I.L.').Show($t)"
            )
            subprocess.Popen(
                ["powershell", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception as exc:
            print("[G.I.L. GESTURE] Toast notification failed: " + str(exc))

    def _adjust_volume(self, delta):
        try:
            from pc_control import get_system_volume, set_system_volume
            new_vol = max(0, min(100, get_system_volume() + delta))
            set_system_volume(new_vol)
            msg = f"Volume {new_vol}%"
            self._say(msg)
            self._write_result(msg)
        except Exception as exc:
            print("[G.I.L. GESTURE] Volume error: " + str(exc))

    def _toggle_dnd(self):
        try:
            from modes import get_current_mode, set_mode
            new_mode = "normal" if get_current_mode() == "dnd" else "dnd"
            msg = set_mode(new_mode)
            self._say(msg)
            self._write_result(f"Mode: {new_mode.upper()}")
        except Exception as exc:
            print("[G.I.L. GESTURE] DND toggle error: " + str(exc))

    # ── Two-hand combos ───────────────────────────────────────────────────────

    def _execute_combo(self, combo_id):
        print("[G.I.L. GESTURE] Combo: " + str(combo_id))
        fixed = {f["id"]: f for f in gesture_catalog.FIXED}.get(combo_id, {})
        self._last_fired = {"gesture": combo_id, "text": str(fixed.get("does", combo_id)).rstrip("."), "ts": time.time()}
        if combo_id == "fist_fist":
            self._lock_screen()
        elif combo_id == "thumbs_thumbs":
            self._max_volume()
        elif combo_id == "hands_hands":
            self._show_desktop()

    def _gestures_off(self):
        """Close down gesture mode itself. The badge says so for a moment first, so
        the user sees it worked instead of the badge just vanishing."""
        self._say("Turning gestures off.")
        self._write_result("Gestures off")
        fn = self._extra.get("gestures_off")
        if fn is None:
            return
        time.sleep(GOODBYE_SECONDS)
        try:
            fn()
        except Exception as exc:
            print("[G.I.L. GESTURE] Turning gestures off failed: " + str(exc))

    def _lock_screen(self):
        plat = gesture_platform.backend()
        if plat is not None:
            return self._report(plat.lock_screen())
        try:
            import subprocess
            subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            self._say("Locking screen.")
            self._write_result("Screen locked")
        except Exception as exc:
            print("[G.I.L. GESTURE] Lock screen error: " + str(exc))

    def _max_volume(self):
        plat = gesture_platform.backend()
        if plat is not None:
            return self._report(plat.max_volume())
        try:
            from pc_control import set_system_volume
            set_system_volume(100)
            self._say("Volume maxed.")
            self._write_result("Volume: 100%")
        except Exception as exc:
            print("[G.I.L. GESTURE] Max volume error: " + str(exc))

    def _show_desktop(self):
        plat = gesture_platform.backend()
        if plat is not None:
            return self._report(plat.show_desktop())
        try:
            import pyautogui
            pyautogui.hotkey("win", "d")
            self._say("Showing desktop.")
            self._write_result("Show desktop")
        except Exception as exc:
            print("[G.I.L. GESTURE] Show desktop error: " + str(exc))

    def _say(self, text):
        if self._speak:
            try:
                self._speak(text)
            except Exception:
                pass

    def _write_result(self, text):
        self._last_fired = {**self._last_fired, "text": text, "ts": time.time()}
        try:
            tmp = RESULT_FILE.with_name("gil_gesture_result_tmp.json")
            tmp.write_text(
                json.dumps({"text": text, "ts": time.time()}),
                encoding="utf-8",
            )
            tmp.replace(RESULT_FILE)
        except Exception:
            pass

    def _read_state(self):
        try:
            return json.loads(GESTURE_FILE.read_bytes())
        except Exception:
            return None
