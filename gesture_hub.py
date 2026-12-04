"""
gesture_hub.py — Project G.I.L.

The gesture setup window: live camera preview, the gesture guide, what each
gesture does, and the guided setup. It's a page in G.I.L.'s own look
(web_chat/gestures.html) opened as an app window, served by a tiny server that
only answers this PC.

Same shape as the Vigil window: stdlib HTTP server, server-sent events for the
live gesture state, a POST /api for everything the page changes. The server
runs inside G.I.L., so it talks to the gesture service directly.
"""

from __future__ import annotations

import ctypes
import json
try:
    from ctypes import wintypes
except Exception:                      # not importable everywhere; only the Windows window code uses it
    wintypes = None
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from fastserver import QuickHTTPServer as ThreadingHTTPServer      # (no slow name lookup at start)
from pathlib import Path

import gesture_catalog as catalog
import gesture_links
import gesture_platform
import gesture_scan
import gesture_service
from logger import get as _get_log

log = _get_log("gesture.hub")

ROOT = Path(__file__).parent
PAGE = ROOT / "web_chat" / "gestures.html"
PROFILE = catalog.DATA_DIR / "_gesture_profile"
PORTS = range(8751, 8761)
WINDOW_TITLE = "Gestures — G.I.L."
MAX_POST = 64 * 1024
_ICONS = {"/favicon.ico": ("gil_icon.ico", "image/x-icon"),
          "/gil_icon.png": ("gil_icon.png", "image/png")}

_httpd: ThreadingHTTPServer | None = None
_port = 0
_clients: list[queue.Queue] = []
_clients_lock = threading.Lock()
_stop = threading.Event()


# ── what the page can ask for ─────────────────────────────────────────────────

def _svc() -> gesture_service.GestureService:
    return gesture_service.get()


def _hold_seconds(gid: str) -> float:
    return round(gesture_scan.hold_seconds(gid, catalog.hold_scale()), 1)


def api_state() -> dict:
    state = catalog.load()
    browsers = gesture_links.installed_browsers()
    prefs = state["prefs"]
    # the browser the user picked (or the default one) and the Google account its profile is signed in with
    chosen = prefs["browser"] if prefs["browser"] != "default" else next(
        (b["id"] for b in browsers if b["default"]), "")
    return {
        "gestures": [dict(g, hold=_hold_seconds(g["id"])) for g in catalog.GESTURES],
        "fixed": catalog.FIXED,
        "poses": catalog.CHECK_POSES,
        "quick": catalog.QUICK,
        "sites": catalog.SITES,
        "apps": catalog.APPS,
        "bindings": state["bindings"],
        "prefs": prefs,
        "browsers": browsers,
        "account": gesture_links.google_account(chosen, prefs["profile"]) if chosen else "",
        "live": _svc().snapshot(),
        "port": _port,
        "os": "mac" if gesture_platform.backend() is not None else "windows",
    }


def api_toggle(on: bool) -> dict:
    msg = _svc().start() if on else _svc().stop()
    return {"message": msg, "live": _svc().snapshot()}


def api_bind(gesture_id: str, binding: dict) -> dict:
    try:
        saved = catalog.set_binding(str(gesture_id), binding)
    except catalog.BindingError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "binding": saved}


def api_parse(text: str) -> dict:
    try:
        parsed = catalog.parse_target(str(text))
    except catalog.BindingError as exc:
        return {"ok": False, "error": str(exc)}
    parsed["ok"] = True
    parsed["google"] = parsed["type"] == "open_url" and catalog.is_google(parsed["target"])
    return parsed


def api_test(gesture_id: str) -> dict:
    ok, msg = _svc().test(str(gesture_id))
    return {"ok": ok, "message": msg}


def api_check(url: str) -> dict:
    """Open a link the way a gesture would, so the user can see for themselves
    that they're signed in there."""
    prefs = catalog.prefs()
    ok, msg = gesture_links.open_url(str(url), prefs["browser"], prefs["profile"])
    return {"ok": ok, "message": msg}


def api_set_browser(browser: str, profile: str = "") -> dict:
    installed = {b["id"]: b for b in gesture_links.installed_browsers()}
    browser = str(browser or "default")
    profile = str(profile or "")
    if browser != "default" and browser not in installed:
        return {"ok": False, "error": "That browser isn't installed."}
    if profile and profile not in {p["dir"] for p in installed.get(browser, {}).get("profiles", [])}:
        return {"ok": False, "error": "That browser profile doesn't exist."}
    catalog.set_pref("browser", browser)
    catalog.set_pref("profile", profile)
    return {"ok": True, "description": gesture_links.describe(browser, profile),
            "account": gesture_links.google_account(browser, profile)}


def api_pref(key: str, value) -> dict:
    try:
        catalog.set_pref(str(key), value)
    except catalog.BindingError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True}


def api_reset() -> dict:
    catalog.reset_bindings()
    return {"ok": True, "bindings": catalog.bindings()}


def api_learn(on: bool, keep: bool = False) -> dict:
    """Setup mode: gestures are recognised and shown but nothing runs."""
    svc = _svc()
    if on:
        msg = svc.begin_setup()
        return {"ok": msg == "ok", "message": "" if msg == "ok" else msg}
    svc.end_setup(bool(keep))
    return {"ok": True}


def api_beat() -> dict:
    _svc().keep_learning()
    return {"ok": True}


def api_record(rec_id: str, seconds=3) -> dict:
    """Hand check: log the next few seconds of what the camera sees as one pose."""
    try:
        ok = _svc().record(str(rec_id), float(seconds))
    except (TypeError, ValueError):
        ok = False
    return {"ok": ok, "error": "" if ok else "The camera isn't running yet."}


def api_record_result(rec_id: str) -> dict:
    summary = gesture_service.record_summary(str(rec_id))
    summary["ok"] = True
    return summary


def api_record_reset() -> dict:
    _svc().record_reset()
    return {"ok": True}


_API = {
    "state": api_state, "toggle": api_toggle, "bind": api_bind, "parse": api_parse,
    "test": api_test, "check": api_check, "set_browser": api_set_browser,
    "pref": api_pref, "reset": api_reset, "learn": api_learn, "beat": api_beat,
    "record": api_record, "record_result": api_record_result, "record_reset": api_record_reset,
}


def _extras() -> dict:
    """API calls and pages the platform adds (the Mac setup / self-check). None on Windows."""
    plat = gesture_platform.backend()
    return {"api": plat.hub_api(), "pages": plat.hub_pages()} if plat is not None else {"api": {}, "pages": {}}


# ── the server ────────────────────────────────────────────────────────────────

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows treats SO_REUSEADDR as "share this port": a second G.I.L. would bind the same one and
    # the page could end up talking to the wrong instance. Fail instead, so start_server() moves on.
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError,
                                          BrokenPipeError)):
            return                    # a window closing mid-request is normal
        log.debug("gesture hub request failed", exc_info=True)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _local(self) -> bool:
        """This PC, addressed as this PC — not a web page rebinding its own
        domain to 127.0.0.1."""
        if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return False
        if any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Host")):
            return False
        host = (self.headers.get("Host") or "").strip().lower()
        host = host[1:host.find("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "::1")

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if not self._local():
            return self._send(403)
        route = self.path.split("?", 1)[0]
        extra_page = _extras()["pages"].get(route)
        if extra_page is not None:
            try:
                return self._send(200, Path(extra_page).read_bytes(), "text/html; charset=utf-8")
            except OSError:
                return self._send(500, b"page is missing")
        if route in ("/", "/index.html", "/gestures.html"):
            try:
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                return self._send(500, b"gestures.html is missing")
        if route == "/events":
            return self._events()
        if route == "/preview.mjpg":
            return self._preview()
        icon = _ICONS.get(route)
        if icon:
            try:
                return self._send(200, (ROOT / "web_chat" / icon[0]).read_bytes(), icon[1])
            except OSError:
                return self._send(404)
        return self._send(404)

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q: queue.Queue = queue.Queue()
        with _clients_lock:
            _clients.append(q)
        last, quiet_since = None, time.time()
        try:
            while not _stop.is_set():
                try:
                    msg = q.get(timeout=0.12)
                    self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    continue
                except queue.Empty:
                    pass
                snap = _svc().snapshot()
                cmp = json.dumps(snap, sort_keys=True)
                if cmp != last:
                    last, quiet_since = cmp, time.time()
                    live = json.dumps({"type": "live", "live": snap})
                    self.wfile.write(f"data: {live}\n\n".encode("utf-8"))
                    self.wfile.flush()
                elif time.time() - quiet_since > 10:
                    quiet_since = time.time()
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            with _clients_lock:
                if q in _clients:
                    _clients.remove(q)
            self.close_connection = True

    def _preview(self):
        """The camera, as a motion-JPEG stream — while this is open, the camera
        process draws and saves the annotated frames."""
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last = b""
        try:
            while not _stop.is_set():
                gesture_service.touch_preview()
                frame = gesture_service.preview_bytes()
                if frame and frame != last:
                    last = frame
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                    self.wfile.flush()
                time.sleep(0.07)
        except Exception:
            pass
        self.close_connection = True

    def do_POST(self):
        # Read the body first, even for a refusal: answering before it's read
        # makes Windows reset the connection.
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > MAX_POST:
            self.close_connection = True
            return self._send(413)
        body = self.rfile.read(n) if n > 0 else b""
        # X-GIL: a header another website can't add to a cross-site request.
        if not (self._local() and self.headers.get("X-GIL") == "1"):
            return self._send(403)
        if self.path.split("?", 1)[0] != "/api":
            return self._send(404)
        try:
            req = json.loads(body or b"{}")
            fn = _API.get(req.get("method", "")) or _extras()["api"].get(req.get("method", ""))
            result = fn(*req.get("args", [])) if fn else None
        except Exception:
            log.error("gesture hub api error", exc_info=True)
            result = None
        self._send(200, json.dumps({"result": result}, ensure_ascii=False).encode("utf-8"),
                   "application/json")


def _push(message: dict) -> None:
    text = json.dumps(message)
    with _clients_lock:
        for q in _clients:
            q.put(text)


def start_server() -> int:
    """Listen on this PC only. Returns the port (0 if none was free)."""
    global _httpd, _port
    if _httpd is not None:
        return _port
    for port in PORTS:
        try:
            _httpd = _Server(("127.0.0.1", port), _Handler)
            break
        except OSError:
            continue
    if _httpd is None:
        log.error("gesture hub couldn't find a free port")
        return 0
    _port = _httpd.server_address[1]
    _stop.clear()
    threading.Thread(target=_httpd.serve_forever, daemon=True, name="GIL-GestureHub").start()
    log.info("gesture hub on 127.0.0.1:%d", _port)
    return _port


def stop_server() -> None:
    global _httpd, _port
    _stop.set()
    if _httpd is not None:
        _httpd.shutdown()
        _httpd.server_close()
    _httpd, _port = None, 0


# ── the window ────────────────────────────────────────────────────────────────

def url(setup: bool = False) -> str:
    return f"http://127.0.0.1:{_port}/" + ("?setup=1" if setup else "")


def _launch_app(address: str) -> bool:
    """The page as its own app window (Edge or Chrome --app, its own profile)."""
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.launch_window(address)
    for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                "msedge", "chrome"):
        try:
            subprocess.Popen(
                [exe, f"--app={address}", "--window-size=1100,800",
                 f"--user-data-dir={PROFILE}", "--no-first-run",
                 "--no-default-browser-check", "--disable-extensions"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return True
        except (FileNotFoundError, OSError):
            continue
    import webbrowser
    return webbrowser.open(address)


_WNDENUMPROC = (ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                if sys.platform == "win32" else None)


def _find_window() -> int:
    if gesture_platform.backend() is not None:
        return 0
    user32 = ctypes.windll.user32
    found: list[int] = []

    def _each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if WINDOW_TITLE in buf.value:
                    found.append(hwnd)
                    return False
        return True
    try:
        user32.EnumWindows(_WNDENUMPROC(_each), 0)
    except Exception:
        return 0
    return found[0] if found else 0


def _raise_window() -> bool:
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.raise_window()
    hwnd = _find_window()
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    try:
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None)
        tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
        if fg_tid != tgt_tid:
            user32.AttachThreadInput(fg_tid, tgt_tid, True)
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        if fg_tid != tgt_tid:
            user32.AttachThreadInput(fg_tid, tgt_tid, False)
    except Exception:
        return False
    return True


def window_open() -> bool:
    plat = gesture_platform.backend()
    if plat is not None:
        return plat.window_open()
    return bool(_find_window())


def open_window(setup: bool = False) -> bool:
    """Open the gesture setup — or bring it forward if it's already open
    (and, if asked for the guided setup, switch it there)."""
    if not start_server():
        return False
    if window_open():
        if setup:
            _push({"type": "view", "view": "setup"})
        _raise_window()
        return True
    return _launch_app(url(setup))
