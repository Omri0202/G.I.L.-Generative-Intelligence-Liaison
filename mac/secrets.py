"""
mac/secrets.py — where the Mac app keeps its keys (the Groq key that powers its brain, and the optional others).

A key is stored in one small file in Application Support/G.I.L., readable only by the person using the Mac
(permission 600) — the same trust level as the `.env` file the Windows version uses, but without asking the
person to edit a file. It is never put in the repository, a log, a report, or a message: everything that shows
a key shows `mask()` of it.

(The Mac's Keychain would be nicer, but an app that is not signed with an Apple developer account gets a new
identity at every update, and the Keychain then asks for the Mac password again for every single key. For a
non-technical user that is worse than the file.)
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

#: name → what it is, whether G.I.L. can run without it, where to get one and how a good one starts
KEYS = {
    "GROQ_API_KEY": {"label": "Groq key (G.I.L.'s brain)", "required": True, "prefix": "gsk_", "min": 30,
                     "url": "https://console.groq.com/keys",
                     "what": "free; it is what lets G.I.L. think and answer"},
    "GROQ_API_KEY_2": {"label": "Second Groq key", "required": False, "prefix": "gsk_", "min": 30,
                       "url": "https://console.groq.com/keys",
                       "what": "optional; a spare for when the first one is busy"},
    "ANTHROPIC_API_KEY": {"label": "Claude key", "required": False, "prefix": "sk-ant-", "min": 30,
                          "url": "https://console.anthropic.com/settings/keys",
                          "what": "optional; a stronger brain for hard questions (paid)"},
    "GEMINI_API_KEY": {"label": "Gemini key", "required": False, "prefix": "", "min": 20,
                       "url": "https://aistudio.google.com/apikey", "what": "optional; a free extra brain and picture-reader"},
    "OPENROUTER_API_KEY": {"label": "OpenRouter key", "required": False, "prefix": "sk-or-", "min": 20,
                           "url": "https://openrouter.ai/keys", "what": "optional; many more brains in one place"},
    "TAVILY_API_KEY": {"label": "Tavily key", "required": False, "prefix": "tvly-", "min": 20,
                       "url": "https://app.tavily.com", "what": "optional; better web research"},
    "ELEVENLABS_API_KEY": {"label": "ElevenLabs key", "required": False, "prefix": "", "min": 20,
                           "url": "https://elevenlabs.io/app/settings/api-keys", "what": "optional; a more natural voice (paid)"},
    "SPOTIFY_CLIENT_ID": {"label": "Spotify client id", "required": False, "prefix": "", "min": 20,
                          "url": "https://developer.spotify.com/dashboard", "what": "optional; control Spotify by voice"},
    "SPOTIFY_CLIENT_SECRET": {"label": "Spotify client secret", "required": False, "prefix": "", "min": 20,
                              "url": "https://developer.spotify.com/dashboard", "what": "optional; goes with the id above"},
    "GITHUB_TOKEN": {"label": "GitHub token", "required": False, "prefix": "", "min": 20,
                     "url": "https://github.com/settings/tokens", "what": "optional; for the coding helper"},
    "AUDD_API_KEY": {"label": "Audd key", "required": False, "prefix": "", "min": 10,
                     "url": "https://dashboard.audd.io", "what": "optional; 'what song is this?'"},
}

_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,40}$")

#: what a "no internet" answer from verify_groq starts with (the setup saves such a key anyway, with a warning)
UNREACHABLE = "I couldn't reach"


def path() -> Path:
    from gilplat import data_dir
    return data_dir() / "secrets.json"


def load() -> dict:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return {k: str(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> bool:
    p = path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".secrets-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            try:
                os.chmod(tmp, 0o600)                       # only this person; (a no-op on Windows)
            except OSError:
                pass
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except OSError:
        return False


def get(name: str) -> str:
    return os.environ.get(name) or load().get(name, "")


def set(name: str, value: str) -> tuple[bool, str]:
    """Save a key (and make it live straight away)."""
    value = (value or "").strip().strip("\"'")
    ok, msg = check_format(name, value)
    if not ok:
        return False, msg
    data = load()
    data[name] = value
    if not _write(data):
        return False, "I couldn't save that on this Mac (is the disk full?)."
    os.environ[name] = value
    return True, "Saved."


def remove(name: str) -> bool:
    data = load()
    if name not in data:
        return True
    del data[name]
    os.environ.pop(name, None)
    return _write(data)


def apply_to_environ() -> list[str]:
    """Put every saved key where the rest of G.I.L. looks for it (the environment). Returns the names applied.
    A key already in the environment (the person set one themselves) wins."""
    applied = []
    for k, v in load().items():
        if _NAME.match(k) and v and not os.environ.get(k):
            os.environ[k] = v
            applied.append(k)
    return applied


def mask(value: str) -> str:
    """'gsk_…a1b2' — enough to recognise a key, never enough to use it."""
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return "…" + v[-2:]
    return (v[:4] if v.startswith(("gsk_", "sk-")) else v[:2]) + "…" + v[-4:]


def check_format(name: str, value: str) -> tuple[bool, str]:
    spec = KEYS.get(name)
    if not _NAME.match(name or ""):
        return False, "That isn't a name I keep."
    if not value:
        return False, "Paste the key first."
    if re.search(r"\s", value):
        return False, "A key has no spaces in it — copy it again, only the key itself."
    if spec:
        if spec["prefix"] and not value.startswith(spec["prefix"]):
            return False, f"This kind of key starts with “{spec['prefix']}”. Copy it again from the website."
        if len(value) < spec["min"]:
            return False, "That looks too short to be the whole key. Copy it again from the website."
    return True, ""


def verify_groq(key: str, get_fn=None) -> tuple[bool, str]:
    """Ask Groq whether the key works (a free request that lists models; nothing is generated or billed)."""
    try:
        if get_fn is None:
            import requests
            get_fn = requests.get
        r = get_fn("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=10)
        code = getattr(r, "status_code", 0)
        if code == 200:
            return True, "Groq accepted the key."
        if code in (401, 403):
            return False, "Groq says this key isn't valid. Copy it again, or make a new one."
        if code == 429:
            return True, "Groq is busy right now, but the key looks right."
        return False, f"Groq answered with an error ({code}). Try again in a minute."
    except Exception as exc:
        return False, f"{UNREACHABLE} Groq ({type(exc).__name__}). Check the internet and try again."
