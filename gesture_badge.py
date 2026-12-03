"""
gesture_badge.py — Project G.I.L.

The small badge that tells the user, at a glance, that their camera is watching
for gestures. It stays on screen, above other windows, for as long as gesture
detection is on — and goes away when it's turned off.

What it shows
  - a pulsing dot: amber while the camera starts, green when ready, red on a problem
  - "Gestures on"; the gesture it sees, the action it's heading for and how
    long to keep holding; and what just ran
  - click: open the gesture settings · drag: move it · right-click: turn off

It's also where G.I.L. asks "turn on gesture detection?" when it starts, with
buttons — the floating toasts are off, and a question nobody can see isn't one.

Drawn with plain tkinter, no transparency tricks, on G.I.L.'s dark palette.
"""

from __future__ import annotations

import ctypes
import math
import time
import tkinter as tk
from tkinter import font as tkfont

import gesture_catalog
from logger import get as _get_log

log = _get_log("gesture.badge")

# G.I.L. 4.0 palette (the same tokens as the chat and the gesture setup)
PAGE, SURF, INPUT, BORDER = "#15161B", "#1C1E26", "#20222C", "#282B36"
TXT, DIM, MUTED = "#E9EAF2", "#9BA0B4", "#787D91"
ACCENT, PURPLE, OK, WARN, FAIL = "#58C4DD", "#A78BFA", "#4ADE80", "#FBBF24", "#F87171"

W, H = 262, 42              # one line: nothing going on
H2 = 64                     # two lines: scanning a gesture, or telling you what ran
ASK_W, ASK_H = 348, 96
MARGIN = 16
FIRED_FOR = 2.6          # seconds a result stays on the badge


def _blend(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))


def _work_area() -> tuple[int, int, int, int]:
    """Left, top, right, bottom of the screen minus the taskbar."""
    try:
        import ctypes.wintypes as wt
        rc = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rc), 0)
        return rc.left, rc.top, rc.right, rc.bottom
    except Exception:
        return 0, 0, 1920, 1040


class GestureBadge(tk.Toplevel):
    def __init__(self, root, service):
        super().__init__(root)
        self._svc = service
        self._alive = True
        self._mode = "status"            # status | ask
        self._drag = None                # (mouse x, mouse y, window x, window y)
        self._moved = False
        self._key = None
        self._tip = ""
        self._after = None
        self._h = H                      # current height — grows while a gesture is being scanned
        self._calm_at = 0.0              # when things last were busy (so it doesn't flap between sizes)

        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.0)
        self.configure(bg=BORDER)
        self.title("G.I.L. gestures")

        self._cv = tk.Canvas(self, bg=SURF, highlightthickness=0, bd=0)
        self._cv.pack(fill="both", expand=True, padx=1, pady=1)
        self._f_main = tkfont.Font(family="Segoe UI Semibold", size=10)
        self._f_small = tkfont.Font(family="Segoe UI", size=9)
        self._f_tiny = tkfont.Font(family="Segoe UI", size=8)

        self._cv.bind("<ButtonPress-1>", self._press)
        self._cv.bind("<B1-Motion>", self._motion)
        self._cv.bind("<ButtonRelease-1>", self._release)
        self._cv.bind("<Button-3>", self._menu)
        self._cv.configure(cursor="hand2")

        self._place(W, H)
        self.deiconify()
        self.update_idletasks()
        self._style_window()
        self._fade(0.0)
        self._tick()

    # ── window plumbing ───────────────────────────────────────────────────────

    def alive(self) -> bool:
        try:
            return self._alive and bool(self.winfo_exists())
        except tk.TclError:
            return False

    def _hwnd(self) -> int:
        return ctypes.windll.user32.GetAncestor(self.winfo_id(), 2) or self.winfo_id()

    def _style_window(self) -> None:
        """Out of the taskbar, never takes focus from what the user is typing in,
        and — on Windows 11 — rounded like the rest of G.I.L."""
        try:
            hwnd = self._hwnd()
            u32 = ctypes.windll.user32
            ex = u32.GetWindowLongW(hwnd, -20)
            u32.SetWindowLongW(hwnd, -20, (ex | 0x80 | 0x08000000) & ~0x40000)  # TOOLWINDOW | NOACTIVATE
            pref = ctypes.c_int(2)                                              # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        except Exception:
            log.debug("badge styling skipped", exc_info=True)

    def _keep_on_top(self) -> None:
        try:
            ctypes.windll.user32.SetWindowPos(self._hwnd(), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        except Exception:
            pass

    def _saved_pos(self) -> tuple[int, int] | None:
        raw = str(gesture_catalog.prefs().get("badge_pos") or "")
        try:
            x, y = (int(v) for v in raw.split(","))
        except ValueError:
            return None
        l, t, r, b = _work_area()
        return (x, y) if l - 50 <= x <= r - 60 and t - 20 <= y <= b - 30 else None

    def _place(self, w: int, h: int, anchor: tuple[int, int] | None = None) -> None:
        """Bottom-right above the taskbar, or where the user dragged it."""
        l, t, r, b = _work_area()
        if anchor:                                   # keep the same bottom-right corner
            x, y = anchor[0] - w, anchor[1] - h
        else:
            saved = self._saved_pos()
            x, y = saved if saved else (r - w - MARGIN, b - h - MARGIN)
        x = max(l, min(x, r - w))
        y = max(t, min(y, b - h))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _fade(self, a: float) -> None:
        if not self.alive():
            return
        a = min(0.97, a + 0.12)
        try:
            self.attributes("-alpha", a)
        except tk.TclError:
            return
        if a < 0.97:
            self.after(16, lambda: self._fade(a))

    # ── modes ─────────────────────────────────────────────────────────────────

    def show_status(self) -> None:
        if not self.alive():
            return
        if self._mode != "status":
            anchor = (self.winfo_x() + self.winfo_width(), self.winfo_y() + self.winfo_height())
            self._mode = "status"
            self._place(W, self._h, anchor)
        self._key = None

    def show_ask(self) -> None:
        if not self.alive():
            return
        if self._mode != "ask":
            anchor = (self.winfo_x() + self.winfo_width(), self.winfo_y() + self.winfo_height())
            self._mode = "ask"
            self._place(ASK_W, ASK_H, anchor)
        self._key = None

    def close(self) -> None:
        self._alive = False
        try:
            if self._after:
                self.after_cancel(self._after)
            self.destroy()
        except tk.TclError:
            pass

    # ── interaction ───────────────────────────────────────────────────────────

    def _press(self, e) -> None:
        self._drag = (e.x_root, e.y_root, self.winfo_x(), self.winfo_y())
        self._moved = False

    def _motion(self, e) -> None:
        if not self._drag:
            return
        dx, dy = e.x_root - self._drag[0], e.y_root - self._drag[1]
        if abs(dx) + abs(dy) > 4:
            self._moved = True
        if self._moved:
            self.geometry(f"+{self._drag[2] + dx}+{self._drag[3] + dy}")

    def _release(self, e) -> None:
        drag, self._drag = self._drag, None
        if self._moved:
            try:
                gesture_catalog.set_pref("badge_pos", f"{self.winfo_x()},{self.winfo_y()}")
            except Exception:
                pass
            return
        if self._mode == "ask":
            self._ask_click(e.x, e.y)
        elif drag:
            self._open_settings()

    def _open_settings(self) -> None:
        try:
            self._svc.open_hub()
        except Exception:
            log.warning("couldn't open the gesture settings", exc_info=True)

    def _menu(self, e) -> None:
        m = tk.Menu(self, tearoff=0, bg=SURF, fg=TXT, activebackground=INPUT,
                    activeforeground=TXT, bd=0, relief="flat", font=self._f_small)
        m.add_command(label="Gesture settings", command=self._open_settings)
        if self._mode == "ask":
            m.add_command(label="Not now", command=lambda: self._answer("no"))
        else:
            m.add_command(label="Turn off gestures", command=lambda: self._svc.stop())
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _answer(self, choice: str) -> None:
        import threading
        def _run():
            msg = self._svc.answer_ask(choice)
            if msg:
                self._svc.tell(msg)
        threading.Thread(target=_run, daemon=True, name="GIL-GestureAnswer").start()

    def _ask_click(self, x: int, y: int) -> None:
        for choice, (x0, x1) in self._buttons().items():
            if x0 <= x <= x1 and 58 <= y <= 86:
                self._answer(choice)
                return

    def _buttons(self) -> dict:
        return {"yes": (14, 124), "always": (132, 232), "no": (240, 334)}

    # ── drawing ───────────────────────────────────────────────────────────────

    def _tick(self) -> None:
        if not self.alive():
            return
        try:
            if self._mode == "ask":
                self._draw_ask()
            else:
                self._draw_status()
            if int(time.time() * 2) % 5 == 0:
                self._keep_on_top()
        except tk.TclError:
            return
        except Exception:
            log.debug("badge draw failed", exc_info=True)
        self._after = self.after(70, self._tick)

    def _text(self, s: str, font, width: int) -> str:
        if font.measure(s) <= width:
            return s
        while s and font.measure(s + "…") > width:
            s = s[:-1]
        return s.rstrip() + "…"

    def _resize(self, h: int) -> None:
        if h == self._h:
            return
        anchor = (self.winfo_x() + self.winfo_width(), self.winfo_y() + self.winfo_height())
        self._h = h
        self._place(W, h, anchor)                      # keeps the same bottom-right corner
        self._key = None

    def _lines(self, s: dict, now: float) -> tuple:
        """(dot colour, headline, small line, progress 0..1) — what the badge says right now."""
        last = s["last"]
        if s["phase"] == "error":
            return FAIL, "Gestures need attention", "click for details", 0.0
        if s["phase"] != "ready":
            return WARN, "Starting gestures…", "Opening the camera", 0.0
        if s["learning"]:
            return PURPLE, "Setup — actions paused", "Nothing runs while you set up", 0.0
        if last.get("text") and now - float(last.get("ts") or 0) < FIRED_FOR:
            who = last.get("name") or ""
            return OK, last["text"], (f"{who} · done" if who else "done"), 1.0
        if s["mode"] == "cursor":
            return PURPLE, "Cursor mode", ("Pointing — moving" if s["moving"] else "Point to move · fist to leave"), 0.0
        st, name, act = s["state"], s["target_name"], s["action_text"]
        if st == "scanning" and name:
            return ACCENT, name, (f"Scanning… → {act}" if act else "Scanning…"), s["progress"]
        if st == "settling":
            return ACCENT, "Hand detected", "Hold a gesture steady", 0.0
        if st == "paused":
            return DIM, name or "Done", "Hold on a moment…", 0.0
        if st == "done":
            return OK, name or "Done", "Done — change gesture to go again", 1.0
        if st == "unsure":
            return ACCENT, "Scanning…", "Hold one gesture steady", 0.0
        return OK, "Gestures on", "ready", 0.0

    def _draw_status(self) -> None:
        s = self._svc.snapshot()
        now = time.time()
        dot, head, sub, prog = self._lines(s, now)
        busy = head != "Gestures on" and s["phase"] == "ready"
        if busy:
            self._calm_at = now
        # two lines while something is happening; back to one a moment after it calms down
        self._resize(H2 if busy or (self._h == H2 and now - self._calm_at < 1.2) else H)
        two = self._h == H2

        self._tip = s["message"] if s["phase"] != "ready" else ""
        pulse = (math.sin(now * 3.2) + 1) / 2
        key = (head, sub, dot, int(prog * 24), int(pulse * 6) if not busy else 0, two)
        if key == self._key:
            return
        self._key = key

        cv = self._cv
        cv.delete("all")
        w = self.winfo_width() - 2
        cy = 20 if not two else 21
        cx = 20
        if dot in (OK, WARN) and not busy:
            r = 5 + pulse * 3
            cv.create_oval(cx - r, cy - r, cx + r, cy + r, outline=_blend(SURF, dot, 0.55 - pulse * 0.35), width=1)
        cv.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=dot, outline="")
        if two:
            cv.create_text(36, 17, text=self._text(head, self._f_main, w - 36 - 12), anchor="w",
                           fill=TXT, font=self._f_main)
            cv.create_text(36, 37, text=self._text(sub, self._f_small, w - 36 - 12), anchor="w",
                           fill=DIM if dot == ACCENT else MUTED, font=self._f_small)
            bx0, bx1, by = 14, w - 14, self._h - 9
        else:
            tail_w = self._f_small.measure(sub) if sub else 0
            head_w = w - 40 - tail_w - (14 if sub else 8)
            cv.create_text(36, cy, text=self._text(head, self._f_main, max(60, head_w)), anchor="w",
                           fill=TXT, font=self._f_main)
            if sub:
                cv.create_text(w - 12, cy, text=self._text(sub, self._f_small, 110), anchor="e",
                               fill=MUTED, font=self._f_small)
            bx0, bx1, by = 14, w - 14, 37
        # scan progress along the bottom edge
        cv.create_line(bx0, by, bx1, by, fill=BORDER, width=2)
        if prog > 0:
            cv.create_line(bx0, by, bx0 + max(3, (bx1 - bx0) * prog), by,
                           fill=OK if prog >= 1.0 else ACCENT, width=2)

    def _draw_ask(self) -> None:
        now = time.time()
        pulse = int((math.sin(now * 3.2) + 1) * 3)
        if self._key == ("ask", pulse):
            return
        self._key = ("ask", pulse)
        cv = self._cv
        cv.delete("all")
        cv.create_oval(15, 15, 25, 25, fill=ACCENT, outline="")
        cv.create_text(36, 20, text="Turn on gesture detection?", anchor="w", fill=TXT, font=self._f_main)
        cv.create_text(36, 40, text=self._text("Hands control volume, media and your sites.",
                                               self._f_small, ASK_W - 36 - 14),
                       anchor="w", fill=MUTED, font=self._f_small)
        labels = {"yes": ("Turn on", True), "always": ("Always", False), "no": ("Not now", False)}
        for choice, (x0, x1) in self._buttons().items():
            text, primary = labels[choice]
            if primary:
                cv.create_rectangle(x0, 58, x1, 86, fill=ACCENT, outline="")
                cv.create_text((x0 + x1) // 2, 72, text=text, fill=PAGE, font=self._f_main)
            else:
                cv.create_rectangle(x0, 58, x1, 86, fill=INPUT, outline=BORDER)
                cv.create_text((x0 + x1) // 2, 72, text=text, fill=DIM, font=self._f_main)
