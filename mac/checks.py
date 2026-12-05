"""
mac/checks.py — "Setup & self-check": what each part of G.I.L. needs, whether it has it, and exactly what to click.

Every feature registers its needs here (a *check*): a title, a status, a plain-words detail,
the instruction to fix it, and buttons that do the fixing (ask for permission, open the right
Settings page…). The setup page (web_chat/mac_check.html), the menu-bar "Setup" item, the
`--self-check` command and the copyable report are all generated from this one list, so a new
feature only has to register its check to get a setup step and a place in the report.

Status words:  ok · todo (needs the user to do something) · fail (broken) · warn (works, but…) · info
"""

from __future__ import annotations

import json
import platform as _platform
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import VERSION, camera_worker, native, paths, permissions, sysinfo, system
from .helper import HELPER

OK, TODO, FAIL, WARN, INFO = "ok", "todo", "fail", "warn", "info"
_ICON = {OK: "OK  ", TODO: "TODO", FAIL: "FAIL", WARN: "WARN", INFO: "info"}

PAGE = paths.resources_dir() / "web_chat" / "mac_check.html"


@dataclass
class Result:
    id: str
    group: str
    title: str
    status: str
    detail: str = ""
    fix: str = ""
    actions: list = field(default_factory=list)      # [{"id": "request:camera", "label": "Ask for access"}]

    def to_dict(self) -> dict:
        return {"id": self.id, "group": self.group, "title": self.title, "status": self.status,
                "detail": self.detail, "fix": self.fix, "actions": self.actions}


# ── the registry ──────────────────────────────────────────────────────────────

_CHECKS: list = []             # (order, id, group, fn)
_DOERS: dict = {}              # action id prefix → fn(arg) -> dict
_manual: dict = {}             # "try:volume_up" → True / False (did it work, said the user)
_manual_notes: dict = {}       # "try:volume_up" → what G.I.L. replied when it ran


def register(check_id: str, group: str, fn, order: int = 100) -> None:
    """Add a check. `fn()` returns a Result (or a list of them)."""
    _CHECKS[:] = [c for c in _CHECKS if c[1] != check_id]
    _CHECKS.append((order, check_id, group, fn))
    _CHECKS.sort(key=lambda c: c[0])


def register_action(prefix: str, fn) -> None:
    """Add something a button can do. `fn(arg)` returns a dict the page shows."""
    _DOERS[prefix] = fn


def run_all() -> list[Result]:
    out: list[Result] = []
    for _, cid, group, fn in list(_CHECKS):
        try:
            res = fn()
        except Exception as exc:                      # a broken check must never break the page
            res = Result(cid, group, cid, FAIL, f"The check itself failed: {type(exc).__name__}: {exc}")
        for r in (res if isinstance(res, list) else [res]):
            if r is not None:
                out.append(r)
    return out


# ── the built-in checks ───────────────────────────────────────────────────────

def _host() -> str:
    return permissions.host_name()


def check_mac() -> Result:
    ver, arch = sysinfo.macos_version(), sysinfo.machine()
    name = sysinfo.macos_name(ver)
    detail = f"macOS {ver or 'unknown'}" + (f" ({name})" if name else "") + f" · {arch or 'unknown chip'}"
    chip = sysinfo.chip()
    if chip:
        detail += f" · {chip}"
    if sysinfo.major(ver) and sysinfo.major(ver) < sysinfo.MIN_MACOS:
        return Result("mac", "Your Mac", "Mac and macOS", FAIL, detail,
                      f"G.I.L. needs macOS {sysinfo.MIN_MACOS} (Big Sur) or newer. This Mac has an older macOS.")
    warn = sysinfo.app_arch_matches_mac()
    return Result("mac", "Your Mac", "Mac and macOS", WARN if warn else OK, detail + (f"\n{warn}" if warn else ""))


def check_app() -> Result:
    libs = sysinfo.library_versions()
    missing = [k for k, v in libs.items() if v == "NOT INSTALLED" and k in ("opencv-python-headless", "mediapipe", "numpy")]
    detail = f"G.I.L. for Mac {VERSION} · Python {_platform.python_version()} · " + ", ".join(
        f"{k.replace('opencv-python-headless', 'opencv')} {v}" for k, v in libs.items() if v != "NOT INSTALLED")
    if missing:
        return Result("app", "Your Mac", "The app's parts", FAIL, detail,
                      "Parts of the app are missing: " + ", ".join(missing) + ". Please send this report to " + HELPER + ".")
    return Result("app", "Your Mac", "The app's parts", OK, detail)


def _perm_result(kind: str, title: str, why: str, needed: bool = True) -> Result:
    state = permissions.status(kind)
    host = _host()
    if state == permissions.GRANTED:
        return Result(kind, "Permissions", title, OK, f"Allowed for “{host}”. ({why})")
    if state == permissions.UNKNOWN:
        return Result(kind, "Permissions", title, WARN if not needed else INFO,
                      "I couldn't read this setting here.", permissions.fix_text(kind, state),
                      [{"id": f"{verb}:{kind}", "label": label} for verb, label in permissions.button_verbs(kind, state)])
    actions = [{"id": f"{verb}:{kind}", "label": label} for verb, label in permissions.button_verbs(kind, state)]
    status = TODO if needed else WARN
    label = {permissions.NOT_ASKED: "Not asked yet", permissions.DENIED: "Switched off",
             permissions.RESTRICTED: "Blocked by a restriction"}.get(state, state)
    return Result(kind, "Permissions", title, status, f"{label} for “{host}”. ({why})",
                  permissions.fix_text(kind, state), actions)


def check_camera_permission() -> Result:
    return _perm_result("camera", "Camera", "to see your hand")


def check_accessibility() -> Result:
    return _perm_result("accessibility", "Accessibility", "to move the pointer, press play/next and lock the screen")


def check_screen_recording() -> Result:
    r = _perm_result("screen", "Screen Recording", "only for screenshots", needed=False)
    if r.status == WARN:
        r.detail += " Without it, screenshots still work through macOS's own shortcut."
    return r


def check_model() -> Result:
    found = paths.find_model()
    if found:
        return Result("model", "Hand detection", "Hand model", OK,
                      f"Found ({round(found.stat().st_size / 1e6, 1)} MB).")
    return Result("model", "Hand detection", "Hand model", WARN,
                  "Not on this Mac yet — G.I.L. downloads it once (8 MB), so the first start needs the internet.")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def check_camera_live(files: camera_worker.Files | None = None, now: float | None = None) -> Result:
    """Is the camera process running and delivering pictures right now?"""
    files = files or camera_worker.Files()
    now = now or time.time()
    st = _read_json(files.status)
    on_action = [{"id": "gestures:on", "label": "Start the camera test"}]
    if not st or now - float(st.get("ts") or 0) > 6:
        return Result("camera_live", "Hand detection", "Camera works", TODO,
                      "The camera isn't running.", "Press “Start the camera test”. The green camera light should come on.", on_action)
    phase = st.get("phase")
    if phase == "permission":
        return Result("camera_live", "Hand detection", "Camera works", TODO, str(st.get("msg") or "Waiting for permission."),
                      "Allow the camera (above), then this continues by itself.")
    if phase == "error":
        return Result("camera_live", "Hand detection", "Camera works", FAIL, str(st.get("msg") or "The camera failed."),
                      "Close any app that uses the camera (FaceTime, Zoom, Photo Booth) and press “Start the camera test” again.", on_action)
    frames = int(st.get("frames") or 0)
    if frames < 3:
        return Result("camera_live", "Hand detection", "Camera works", TODO, "Starting the camera…")
    w, h = (st.get("size") or [0, 0])[:2]
    return Result("camera_live", "Hand detection", "Camera works", OK,
                  f"Pictures arriving: {w}×{h}, about {st.get('fps', 0)} per second (camera #{st.get('camera_index', 0)}).")


def check_hand(files: camera_worker.Files | None = None, now: float | None = None) -> Result:
    """Has a hand been seen? Looks at the camera process's own counters, so a hand seen a moment ago still counts."""
    files = files or camera_worker.Files()
    now = now or time.time()
    st = _read_json(files.status)
    g = _read_json(files.gesture)
    if not st or now - float(st.get("ts") or 0) > 6:
        return Result("hand", "Hand detection", "Your hand is seen", INFO, "Start the camera test first.")
    if not st.get("model_ready"):
        return Result("hand", "Hand detection", "Your hand is seen", TODO, "The hand model is still loading…")
    if g.get("hand") and now - float(g.get("ts") or 0) < 2:
        return Result("hand", "Hand detection", "Your hand is seen", OK,
                      f"A hand is in view right now — it looks like: {g.get('gesture') or 'no particular gesture'}.")
    if int(st.get("hands_seen") or 0) > 0:
        return Result("hand", "Hand detection", "Your hand is seen", OK,
                      f"A hand was seen {st['hands_seen']} time(s) during this test.")
    return Result("hand", "Hand detection", "Your hand is seen", TODO, "No hand yet.",
                  "Hold your open hand up to the camera, about an arm's length away, with good light behind the camera.")


def check_actions() -> list[Result]:
    """One line per thing a gesture can do, each with a 'Try it' button and the user's answer."""
    import gesture_catalog
    out = []
    for q in gesture_catalog.QUICK:
        if q["id"] == "gestures_off":
            continue
        key = f"try:{q['id']}"
        said = _manual.get(key)
        status = OK if said is True else FAIL if said is False else INFO
        detail = {True: "You said it worked.", False: "You said it did NOT work.", None: "Not tried yet."}[said]
        if _manual_notes.get(key):
            detail += f"  G.I.L. replied: “{_manual_notes[key]}”"
        out.append(Result(f"act_{q['id']}", "What the gestures do", q["label"], status, detail,
                          actions=[{"id": key, "label": "Try it", "confirm": "This will lock your Mac. Try it?"
                                    if q["id"] == "lock_screen" else ""}]))
    return out


# ── report ────────────────────────────────────────────────────────────────────

def _log_tail(lines: int = 25) -> str:
    import os
    log = Path(os.environ.get("GIL_LOG_DIR") or paths.logs_dir()) / "gil.log"
    try:
        return "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no log yet)"


_SECRET_PATTERNS = [
    # a key with a well-known beginning (Groq, Claude, OpenAI-style, OpenRouter, Tavily, GitHub, Slack, Google…)
    (re.compile(r"\b(gsk_|sk-ant-|sk-or-|sk-|tvly-|ghp_|gho_|github_pat_|xox[abpr]-|AIza|ya29\.)[A-Za-z0-9_\-\.]{6,}"), r"\1…(hidden)"),
    # "Authorization: Bearer abc…"
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-~+/=]{8,}"), r"\1 (hidden)"),
    # "token=abc…", "password: abc…", "api key is abc…", "client_secret = abc…"
    (re.compile(r"""(?i)\b(password|passwd|pwd|token|secret|api[_ -]?key|client[_ -]?secret)(\s*[=:]\s*|\s+is\s+)[^\s,;"']+"""),
     r"\1\2(hidden)"),
    # an email address
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "(email hidden)"),
    # any other long unbroken run of letters and digits: a key or a token of some kind
    (re.compile(r"\b(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}\b"), "(hidden)"),
]


def redact(text: str) -> str:
    """The report is pasted into a message, so keys, tokens, passwords and email addresses are blanked out of it first."""
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def report_text(results: list[Result] | None = None, include_log: bool = True) -> str:
    """Plain text the user can paste into a message."""
    results = results if results is not None else run_all()
    snap = sysinfo.snapshot()
    lines = [
        "G.I.L. for Mac — self-check report",
        f"Made: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"App: version {VERSION} · {'packaged app' if snap['frozen'] else 'run from source'} · Python {snap['python']}",
        f"Mac: macOS {snap['macos']} {snap['macos_name']} · {snap['model']} · {snap['chip']} · {snap['memory_gb']} GB · "
        f"app build: {snap['arch']}" + (" (Rosetta)" if snap["rosetta"] else ""),
        "Parts: " + ", ".join(f"{k} {v}" for k, v in snap["libs"].items()),
        "",
    ]
    group = None
    for r in results:
        if r.group != group:
            group = r.group
            lines += ["", f"== {group} =="]
        lines.append(f"[{_ICON.get(r.status, r.status)}] {r.title}: {r.detail.replace(chr(10), ' ')}")
        if r.fix and r.status in (TODO, FAIL, WARN):
            lines.append(f"        what to do: {r.fix}")
    bad = [r for r in results if r.status in (FAIL, TODO)]
    lines += ["", f"Summary: {len(results) - len(bad)} of {len(results)} fine; "
                  f"{len([r for r in results if r.status == FAIL])} broken, "
                  f"{len([r for r in results if r.status == TODO])} still to do."]
    if include_log:
        lines += ["", "-- last lines of the log --", _log_tail()]
    return redact("\n".join(lines))


# ── what the page can do ──────────────────────────────────────────────────────

def _do_request(kind: str) -> dict:
    state = permissions.request(kind)
    return {"ok": True, "state": state, "message": permissions.after_request_text(kind, state)}


def _do_settings(kind: str) -> dict:
    return {"ok": permissions.open_settings(kind), "message": "Opened System Settings."}


def _do_finder(kind: str) -> dict:
    ok = permissions.reveal_app()
    host = permissions.host_name()
    return {"ok": ok, "message": (f"{host} is shown in Finder. Drag it into the list in {permissions.where_in_settings(kind)} "
                                  f"(or press the “+” under that list and choose it), then switch it on.") if ok
            else "I couldn't open Finder. Look for GIL in your Applications folder."}


def _do_reset(kind: str) -> dict:
    ok, message = permissions.reset(kind)
    return {"ok": ok, "message": message}


def camera_comes_up(timeout: float = 25.0, files: camera_worker.Files | None = None, sleep=time.sleep, clock=time.time) -> dict:
    """After “turn the camera on”: wait until pictures really arrive — or say why they don't. Never just “it's on”."""
    files = files or camera_worker.Files()
    deadline = clock() + timeout
    last = ""
    while True:
        now = clock()
        st = _read_json(files.status)
        fresh = bool(st) and now - float(st.get("ts") or 0) < 6
        phase = st.get("phase") if fresh else ""
        if phase == "error":
            return {"ok": False, "message": str(st.get("msg") or "The camera failed to start.")}
        if phase == "permission":
            last = str(st.get("msg") or "Waiting for permission to use the camera.")
        elif fresh and int(st.get("frames") or 0) >= 3:
            w, h = (st.get("size") or [0, 0])[:2]
            more = "" if st.get("model_ready") else " The hand model is still loading (the first time it downloads 8 MB)."
            return {"ok": True, "message": f"The camera is on and pictures are arriving ({w}×{h}).{more} Hold your open hand up to it."}
        elif fresh:
            last = str(st.get("msg") or "Starting the camera…")
        if now >= deadline:
            break
        sleep(0.5)
    if phase == "permission":
        return {"ok": False, "waiting": True, "message": last + " Allow the camera for G.I.L. in the box macOS shows, then press this again."}
    return {"ok": False, "message": ("The camera hasn't started yet. " + last).strip() +
            " If it stays like this, press “Send a problem report”."}


def _do_gestures(arg: str) -> dict:
    import gesture_service
    svc = gesture_service.get()
    if arg != "on":
        return {"ok": True, "message": svc.stop()}
    message = svc.start()
    if not svc.is_on():                                  # it could not even begin: `message` says why
        return {"ok": False, "message": message}
    return camera_comes_up()


def _do_try(action_id: str) -> dict:
    import gesture_catalog
    if action_id not in gesture_catalog.QUICK_BY_ID or action_id == "gestures_off":
        return {"ok": False, "message": "Not something I can try."}
    res = system.run_quick(action_id)
    if res is None:
        return {"ok": False, "message": "Not something I can try."}
    ok, msg = res
    _manual_notes[f"try:{action_id}"] = msg
    return {"ok": ok, "message": msg}


register("mac", "Your Mac", check_mac, 10)
register("app", "Your Mac", check_app, 20)
register("camera", "Permissions", check_camera_permission, 30)
register("accessibility", "Permissions", check_accessibility, 40)
register("screen", "Permissions", check_screen_recording, 50)
register("model", "Hand detection", check_model, 60)
register("camera_live", "Hand detection", check_camera_live, 70)
register("hand", "Hand detection", check_hand, 80)
register("actions", "What the gestures do", check_actions, 90)
register_action("request", _do_request)
register_action("settings", _do_settings)
register_action("finder", _do_finder)
register_action("reset", _do_reset)
register_action("gestures", _do_gestures)
register_action("try", _do_try)


def api_state() -> dict:
    res = run_all()
    return {"results": [r.to_dict() for r in res], "report": report_text(res), "version": VERSION,
            "host": _host()}


def api_do(action_id: str) -> dict:
    prefix, _, arg = str(action_id).partition(":")
    fn = _DOERS.get(prefix)
    if fn is None:
        return {"ok": False, "message": "I don't know that button."}
    try:
        return fn(arg)
    except Exception as exc:
        return {"ok": False, "message": f"That didn't work: {type(exc).__name__}: {exc}"}


def api_mark(action_id: str, worked) -> dict:
    """The user's answer to 'did it work?'."""
    _manual[str(action_id)] = bool(worked)
    return {"ok": True}


def api_report() -> dict:
    return {"report": report_text()}


def api_send_report(note: str = "") -> dict:
    """The one-click problem report: a file, a copy on the clipboard, Finder, and an email if there is an address."""
    from . import report
    return report.send(str(note or ""))


def api() -> dict:
    return {"mac_state": api_state, "mac_do": api_do, "mac_mark": api_mark, "mac_report": api_report,
            "mac_send_report": api_send_report}


def pages() -> dict:
    return {"/check": PAGE, "/setup-check": PAGE}
