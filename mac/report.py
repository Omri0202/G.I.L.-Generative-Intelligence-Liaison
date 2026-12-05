"""
mac/report.py — “Send a problem report”: one button, no thinking.

It gathers what someone needs to find out what went wrong — the self-check, what is allowed in Settings, the state of the camera
process, the last lines of G.I.L.'s log and of the camera log, anything about a crash, and which files G.I.L. has made (names
only) — into ONE text file, then:

  * saves it in G.I.L.'s own Logs folder (not the Desktop: macOS asks the person for permission before a program may write there),
  * copies the same text to the clipboard,
  * shows the file in Finder, selected, ready to attach to a message,
  * and, if the person knows who helps them (an email address in the setup, or built into this copy), opens a ready-addressed
    email — the person only presses Cmd+V and Send.

Keys, passwords, tokens and email addresses are blanked out of everything (checks.redact), and the person's user name is
hidden from file paths. Every outside effect (clipboard, Finder, mail) is handed in, so the tests never touch a real Mac.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import VERSION, camera_worker, checks, paths, proc
from .helper import HELPER, HELPER_EMAIL

LOG_LINES = 250
CAMERA_LOG_LINES = 150
CRASH_REPORTS = 2
CRASH_CHARS = 7000
MAX_CHARS = 400_000
KEEP_REPORTS = 10
SUBJECT = "G.I.L. problem report"


# ── what goes in ──────────────────────────────────────────────────────────────

def _log_dir() -> Path:
    return Path(os.environ.get("GIL_LOG_DIR") or paths.logs_dir())


def _data_dir() -> Path:
    return Path(os.environ.get("GIL_DATA_DIR") or paths.support_dir())


def _tail(path: Path, lines: int) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(nothing yet)"
    return "\n".join(text.splitlines()[-lines:]) or "(empty)"


def crash_text(diagnostics: Path | None = None, now: float | None = None) -> str:
    """What the app wrote down when it fell over, and the newest crash reports macOS made for it (if any)."""
    now = now or time.time()
    out = []
    own = _log_dir() / "crash.txt"
    if own.exists():
        out.append("crash.txt (G.I.L.'s own note):\n" + _tail(own, 60))
    folder = diagnostics if diagnostics is not None else paths.home() / "Library" / "Logs" / "DiagnosticReports"
    try:
        found = [p for p in folder.iterdir()
                 if p.name.lower().startswith(("gil", "g.i.l")) and p.suffix.lower() in (".ips", ".crash", ".diag")
                 and now - p.stat().st_mtime < 14 * 86400]
    except OSError:
        found = []
    for p in sorted(found, key=lambda q: q.stat().st_mtime, reverse=True)[:CRASH_REPORTS]:
        try:
            body = p.read_text(encoding="utf-8", errors="replace")[:CRASH_CHARS]
        except OSError:
            continue
        out.append(f"macOS crash report {p.name}:\n{body}")
    return "\n\n".join(out) or "(no crash was written down)"


def _json_line(path: Path) -> str:
    try:
        return json.dumps(json.loads(Path(path).read_text(encoding="utf-8")), ensure_ascii=False, sort_keys=True)
    except (OSError, ValueError):
        return "(none)"


def camera_state(files: camera_worker.Files | None = None) -> str:
    files = files or camera_worker.Files()
    status = _json_line(files.status)
    try:
        age = f"{time.time() - files.status.stat().st_mtime:.0f} s ago"
    except OSError:
        age = "never written"
    return f"camera process status ({age}): {status}\nlast gesture: {_json_line(files.gesture)}"


def files_made(folder: Path | None = None, limit: int = 70) -> str:
    """Names and sizes only — never what is inside (a face file, a key store)."""
    folder = Path(folder) if folder else _data_dir()
    rows = []
    try:
        for root, dirs, names in os.walk(folder):
            depth = len(Path(root).relative_to(folder).parts)
            if depth >= 2:
                dirs[:] = []
            for n in sorted(names):
                p = Path(root) / n
                try:
                    rows.append(f"{p.relative_to(folder).as_posix()}  ({p.stat().st_size} bytes)")
                except OSError:
                    continue
    except OSError:
        pass
    if not rows:
        return "(nothing yet)"
    return "\n".join(rows[:limit]) + (f"\n… and {len(rows) - limit} more" if len(rows) > limit else "")


def setup_progress() -> str:
    try:
        from . import setup_flow
        state = setup_flow.state()
        return "\n".join(f"{s['title']} — {s['status']}" for s in state.get("steps", []))
    except Exception as exc:                            # a report must come out even when the setup page is what broke
        return f"(couldn't read the setup: {type(exc).__name__})"


def anonymise(text: str) -> str:
    """Hide keys and addresses (checks.redact) and the person's user name in file paths."""
    home = str(paths.home())
    if len(home) > 1:
        text = text.replace(home, "~")
    text = re.sub(r"/Users/[^/\s\"']+", "/Users/(you)", text)
    return checks.redact(text)


def build(note: str = "", results=None) -> str:
    """The whole report, as text."""
    note = (note or "").strip()
    head = [f"G.I.L. for Mac {VERSION} — problem report", f"Made: {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    if note:
        head += ["== What the person says went wrong ==", note[:2000], ""]
    body = checks.report_text(results, include_log=False)
    parts = ["\n".join(head), body,
             "== Setup progress ==\n" + setup_progress(),
             "== The camera ==\n" + camera_state(),
             "== Files G.I.L. has made (names only) ==\n" + files_made(),
             "== Anything about a crash ==\n" + crash_text(),
             f"== G.I.L.'s log (last {LOG_LINES} lines) ==\n" + _tail(_log_dir() / "gil.log", LOG_LINES),
             f"== The camera's log (last {CAMERA_LOG_LINES} lines) ==\n" + _tail(_log_dir() / "camera.log", CAMERA_LOG_LINES)]
    return anonymise("\n\n".join(parts))[:MAX_CHARS]


# ── where it goes ─────────────────────────────────────────────────────────────

def reports_dir() -> Path:
    return _log_dir() / "Reports"


def save(text: str, folder: Path | None = None, now: datetime | None = None) -> Path | None:
    """Write the report to its own file; None if the disk won't take it. Older reports are tidied away."""
    folder = Path(folder) if folder else reports_dir()
    now = now or datetime.now()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"GIL problem report {now.strftime('%Y-%m-%d %H%M%S')}.txt"
        target.write_text(text, encoding="utf-8")
        for old in sorted(folder.glob("GIL problem report *.txt"), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_REPORTS:]:
            try:
                old.unlink()
            except OSError:
                pass
        return target
    except OSError:
        return None


def helper_email() -> str:
    """Who the report goes to: an address typed in the setup, else the one built into this copy of the app, else nobody."""
    for value in (os.environ.get("GIL_HELPER_EMAIL", ""), _saved_helper_email(), HELPER_EMAIL):
        value = (value or "").strip()
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            return value
    return ""


def _saved_helper_email() -> str:
    try:
        from . import setup_flow
        return str(setup_flow.saved_value("helper_email") or "")
    except Exception:
        return ""


def mail_link(to: str, note: str = "") -> str:
    body = ("Hello,\n\nG.I.L. isn't working properly. The full report is already copied: click here and press Cmd+V to paste it, "
            "then press Send.\n\n" + (("What went wrong: " + note.strip()[:500] + "\n") if note.strip() else ""))
    return f"mailto:{quote(to)}?subject={quote(SUBJECT)}&body={quote(body)}"


def _copy(text: str) -> bool:
    return proc.run([proc.PBCOPY], 5, input_text=text)[0] == 0


def _reveal(path: Path) -> bool:
    return proc.run([proc.OPEN, "-R", str(path)], 8)[0] == 0


def _open(link: str) -> bool:
    return proc.run([proc.OPEN, link], 8)[0] == 0


def send(note: str = "", *, copy=_copy, reveal=_reveal, open_link=_open, folder: Path | None = None, results=None,
         now: datetime | None = None) -> dict:
    """Make the report and hand it to the person. Never raises: the answer says what happened, in plain words."""
    try:
        text = build(note, results)
    except Exception as exc:                            # even a broken self-check must not stop the report
        text = anonymise(f"G.I.L. for Mac {VERSION} — problem report\n(the report itself failed: {type(exc).__name__}: {exc})\n\n"
                         f"{note}\n\n{_tail(_log_dir() / 'gil.log', LOG_LINES)}")
    path = save(text, folder, now)
    copied = bool(_safe(copy, text))
    shown = bool(path and _safe(reveal, path))
    to = helper_email()
    mailed = bool(to and _safe(open_link, mail_link(to, note)))
    where = f"“{path.name}”" if path else "(it couldn't be saved as a file)"
    if mailed:
        message = (f"The report is ready: {where} is shown in Finder, and a copy is on your clipboard. "
                   f"An email to {to} is open — press Cmd+V to paste the report into it, then press Send.")
    elif copied or shown:
        message = (f"The report is ready: {where} is shown in Finder, and a copy is on your clipboard. "
                   f"Send it to {HELPER} — attach the file, or paste the copy into a message (Cmd+V).")
    else:
        message = "I couldn't make the report. Please tell " + HELPER + " what you saw instead."
    return {"ok": bool(path or copied), "message": message, "path": str(path or ""), "copied": copied, "shown": shown,
            "mailed": mailed, "to": to, "size": len(text)}


def _safe(fn, arg) -> bool:
    try:
        return bool(fn(arg))
    except Exception:
        return False


def ask_note(run=proc.osascript) -> str | None:
    """A small box: “What went wrong?” (can be left empty). None if the person pressed Cancel."""
    script = ('text returned of (display dialog "What went wrong? (You can leave this empty.)" default answer "" '
              'with title "G.I.L. problem report" buttons {"Cancel", "Make the report"} default button 2)')
    rc, out, _ = run(script, 300)
    return out.strip() if rc == 0 else None
