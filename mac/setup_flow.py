"""
mac/setup_flow.py — the long, guided first-run setup of G.I.L. for Mac.

The person is walked through everything G.I.L. needs, one step at a time, each step saying in plain words why it
exists, what to do, and whether it worked:

    welcome → you → account → face → brain → voice → permissions → gestures → login → google → extras → finish

Three steps are required (who you are, an account, the Groq key that gives G.I.L. its brain). The others can be
skipped and done later from the menu-bar ◈ → “Setup guide…”. Nothing here draws anything: the page
(web_chat/mac_setup.html) asks `state()` what to show and sends buttons to `do()`, so all of it is testable
on any computer. The status of every step is read live from the real thing (the account database, the key file,
the macOS permission), never remembered — so it can't drift out of date.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from logger import get as _get_log

from . import accounts, checks, launchd, paths, permissions, proc, secrets
from .helper import HELPER

log = _get_log("mac.setup")

PAGE = paths.resources_dir() / "web_chat" / "mac_setup.html"

STEPS = [
    ("welcome", "Welcome", "What is about to happen"),
    ("you", "About you", "Your name and language"),
    ("account", "Your password", "So only you can open G.I.L."),
    ("face", "Your face", "Open G.I.L. by looking at the camera"),
    ("brain", "G.I.L.'s brain", "A free key that lets G.I.L. think"),
    ("voice", "Voice", "Hear G.I.L. and let it hear you"),
    ("permissions", "Mac permissions", "What macOS has to allow"),
    ("gestures", "Hand gestures", "Control the Mac with your hand"),
    ("login", "Start with the Mac", "Open G.I.L. when you log in"),
    ("google", "Email & calendar", "Connect your Google account"),
    ("extras", "Extras", "Optional keys for more abilities"),
    ("finish", "All set", "Check everything and start"),
]
STEP_IDS = [s[0] for s in STEPS]
REQUIRED = ("you", "account", "brain")

DONE, TODO, SKIPPED, INFO, FAIL = "done", "todo", "skipped", "info", "fail"

LANGUAGES = {"english": ["English"], "hebrew": ["Hebrew", "English"], "both": ["English", "Hebrew"]}
VOICES = [("en-GB-RyanNeural", "English — British man"), ("en-US-GuyNeural", "English — American man"),
          ("en-US-JennyNeural", "English — American woman"), ("he-IL-AvriNeural", "Hebrew — man"),
          ("he-IL-HilaNeural", "Hebrew — woman")]

_lock = threading.RLock()
_jobs: dict = {}
_on_complete: list = []


# ── what is remembered ──────────────────────────────────────────────────────────

def _data() -> Path:
    from gilplat import data_dir
    return data_dir()


def _state_file() -> Path:
    return _data() / "mac_setup.json"


def _load() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    try:
        _state_file().parent.mkdir(parents=True, exist_ok=True)
        tmp = _state_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, _state_file())
    except OSError:
        log.warning("could not save the setup progress", exc_info=True)


def _update(**changes) -> dict:
    with _lock:
        data = _load()
        data.update(changes)
        _save(data)
        return data


def on_complete(fn) -> None:
    """Call fn() when the person finishes the setup (the app then starts G.I.L. properly)."""
    _on_complete.append(fn)


# ── the profile (who the person is) ─────────────────────────────────────────────

def _profile_file() -> Path:
    return _data() / "user_profile.json"


def profile() -> dict:
    try:
        data = json.loads(_profile_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_profile(name: str, language: str = "english", email: str = "") -> tuple[bool, str]:
    name = " ".join((name or "").split())
    if not name:
        return False, "Type the name G.I.L. should call you."
    if len(name) > 40:
        return False, "That name is too long."
    email = (email or "").strip()
    if email and ("@" not in email or " " in email or "." not in email.split("@")[-1]):
        return False, "That doesn't look like an email address. Leave it empty if you prefer."
    data = profile()
    data["name"] = name
    data["address_as"] = name
    langs = LANGUAGES.get(language, LANGUAGES["english"])
    data["fluent_in"] = list(langs)
    data["native_language"] = langs[0]
    data.setdefault("tech_stack", [])
    data.setdefault("daily_apps", [])
    data.setdefault("main_project", "")
    if email:
        data["email"] = email
    else:
        data.pop("email", None)
    try:
        _profile_file().parent.mkdir(parents=True, exist_ok=True)
        _profile_file().write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        return False, f"I couldn't save that ({exc.strerror or exc})."
    os.environ["GIL_USER"] = name
    return True, f"Nice to meet you, {name}."


# ── small facts read from the real thing ────────────────────────────────────────

def name() -> str:
    return str(profile().get("address_as") or profile().get("name") or "").strip()


def _face_names() -> list[str]:
    try:
        raw = json.loads((_data() / "face_embeddings.json").read_text(encoding="utf-8"))
        return sorted(k for k, v in raw.items() if v) if isinstance(raw, dict) else []
    except (OSError, ValueError):
        return []


def _face_models() -> bool:
    try:
        from . import faceonnx
        return faceonnx.have_models()
    except Exception:
        return False


def _google_files() -> dict:
    d = _data()
    return {"credentials": (d / "gmail_credentials.json").is_file(),
            "gmail": (d / "gmail_token.json").is_file(),
            "calendar": (d / "calendar_token.json").is_file()}


def _config_get(key: str, default=None):
    try:
        import gil_config
        return gil_config.get(key, default)
    except Exception:
        return default


def _config_set(key: str, value) -> bool:
    try:
        import gil_config
        gil_config.set(key, value)
        return True
    except Exception:
        return False


def _gesture_prefs() -> dict:
    try:
        import gesture_catalog
        return gesture_catalog.prefs()
    except Exception:
        return {}


# ── background jobs (anything that takes more than a moment) ────────────────────

def _job(name_: str) -> dict:
    with _lock:
        return dict(_jobs.get(name_) or {"running": False, "ok": None, "message": "", "progress": None})


def _run_job(name_: str, fn) -> bool:
    """Start fn(report) on a thread; fn returns (ok, message). False if that job is already running."""
    with _lock:
        if (_jobs.get(name_) or {}).get("running"):
            return False
        _jobs[name_] = {"running": True, "ok": None, "message": "Starting…", "progress": None, "at": time.time()}

    def report(message: str = "", progress=None) -> None:
        with _lock:
            j = _jobs.get(name_)
            if j is not None:
                if message:
                    j["message"] = message
                if progress is not None:
                    j["progress"] = progress

    def work():
        try:
            ok, message = fn(report)
        except Exception as exc:                          # the page must always get an answer
            log.warning("setup job %s failed", name_, exc_info=True)
            ok, message = False, f"That didn't work: {type(exc).__name__}: {exc}"
        with _lock:
            _jobs[name_] = {"running": False, "ok": bool(ok), "message": message, "progress": None, "at": time.time()}

    threading.Thread(target=work, daemon=True, name=f"GIL-Setup-{name_}").start()
    return True


def wait_for_jobs(timeout: float = 5.0) -> None:
    """For tests: wait until no job is running."""
    end = time.time() + timeout
    while time.time() < end:
        with _lock:
            if not any(j.get("running") for j in _jobs.values()):
                return
        time.sleep(0.01)


def _reset_jobs() -> None:
    with _lock:
        _jobs.clear()


# ── the steps ───────────────────────────────────────────────────────────────────

def _act(action_id: str, label: str, primary: bool = False, confirm: str = "", fields: bool = False) -> dict:
    return {"id": action_id, "label": label, "primary": primary, "confirm": confirm, "fields": fields}


def _field(name_: str, label: str, kind: str = "text", value: str = "", hint: str = "", placeholder: str = "",
           options: list | None = None) -> dict:
    out = {"name": name_, "label": label, "type": kind, "value": value, "hint": hint, "placeholder": placeholder}
    if options:
        out["options"] = [{"value": v, "label": lab} for v, lab in options]
    return out


def _step_welcome(st: dict) -> dict:
    return {"status": DONE if st.get("started") else TODO,
            "detail": "This takes about ten minutes. G.I.L. will explain every step and check that it worked. "
                      "You need: the internet, a camera and microphone (the ones in your Mac are fine), "
                      "and about ten minutes of quiet.",
            "items": [{"label": "A name and a password", "status": INFO, "detail": "so only you can open G.I.L."},
                      {"label": "Your face", "status": INFO, "detail": "so G.I.L. can open by looking at you"},
                      {"label": "A free “Groq” key", "status": INFO, "detail": "G.I.L.'s brain — I'll show you where to get it"},
                      {"label": "Voice, permissions, gestures", "status": INFO, "detail": "each one is tested before moving on"},
                      {"label": "Gmail and Calendar", "status": INFO, "detail": "optional"}],
            "actions": [_act("welcome.start", "Let's begin", True)]}


def _step_you(st: dict) -> dict:
    p = profile()
    nm = name()
    lang = {tuple(v): k for k, v in LANGUAGES.items()}.get(tuple(str(x) for x in (p.get("fluent_in") or [])), "english")
    return {"status": DONE if nm else TODO,
            "detail": (f"G.I.L. will call you {nm}." if nm else "Tell G.I.L. what to call you."),
            "fields": [_field("name", "What should G.I.L. call you?", value=nm, placeholder="Your first name"),
                       _field("language", "Which language do you speak?", "select", value=lang,
                              options=[("english", "English"), ("hebrew", "עברית — Hebrew"), ("both", "Both")]),
                       _field("email", "Your email address (optional)", value=str(p.get("email") or ""),
                              placeholder="you@example.com",
                              hint="Only used to remind you which Google account to connect later. It is not sent anywhere.")],
            "actions": [_act("you.save", "Save", True, fields=True)]}


def _step_account(st: dict) -> dict:
    names = accounts.usernames()
    if names:
        return {"status": DONE, "detail": f"Account “{names[0]}” is set up. G.I.L. asks for this password whenever your face "
                                          "isn't recognised.",
                "fields": [_field("password", "Your password (to test it, or to change it)", "password"),
                           _field("new_password", "A new password (only to change it)", "password",
                                  hint="At least 8 characters."),
                           _field("new_confirm", "The new password again", "password")],
                "actions": [_act("account.test", "Test my password", fields=True),
                            _act("account.change", "Change my password", fields=True),
                            _act("account.reset", "I forgot it — start a new one", fields=True,
                                 confirm="Forgot your password? Fill in the two “new password” boxes first. macOS will then ask for "
                                         "the password you use to log in to this Mac, to prove it is you. Continue?")],
                "items": [{"label": f"Account “{names[0]}”", "status": DONE, "detail": "password stored scrambled (never readable)"}],
                "note": "Forgotten password: type a new one in the two “new password” boxes and press “I forgot it”. "
                        "macOS asks for your Mac's password; nothing else is lost."}
    return {"status": TODO,
            "detail": "Choose a password. G.I.L. keeps it only on this Mac, scrambled so even G.I.L. can't read it back. "
                      "You'll need it if the camera can't see you.",
            "fields": [_field("username", "Sign-in name", value=name(), placeholder="Usually your first name"),
                       _field("password", "Password", "password", hint="At least 8 characters. Don't reuse a password from a bank."),
                       _field("confirm", "Type it again", "password")],
            "actions": [_act("account.create", "Create my password", True, fields=True)]}


def _step_face(st: dict) -> dict:
    who = accounts.usernames()
    enrolled = _face_names()
    models = _face_models()
    d_job, e_job, t_job = _job("face_download"), _job("face_enrol"), _job("face_test")
    items = [{"label": "Face recognition files", "status": DONE if models else TODO,
              "detail": "on this Mac" if models else "not downloaded yet (about 120 MB, once)"},
             {"label": "Your face", "status": DONE if enrolled else TODO,
              "detail": f"registered as {', '.join(enrolled)}" if enrolled else "not registered yet"}]
    acts = []
    if not models:
        acts.append(_act("face.download", "1. Download the face files", not models))
    if not who:
        detail = "First make your password (the step before this one), then come back here."
        status = TODO
    elif not models:
        detail = "G.I.L. first needs its face-recognition files. Press the button; it takes a minute."
        status = TODO
    elif not enrolled:
        detail = ("Press “Register my face”. A full-screen camera page opens and uses G.I.L.'s own camera. The first time, macOS asks "
                  "to allow the camera for G.I.L. — press OK (or Allow). Look straight at the camera in good light; it takes a few seconds.")
        status = TODO
        acts.append(_act("face.enrol", "Register my face", True))
    else:
        detail = "Your face is registered. Try it: G.I.L. will look at you and say who it sees."
        status = DONE
        acts.append(_act("face.test", "Test it — look at the camera", True))
        acts.append(_act("face.enrol", "Register again (better light)"))
        acts.append(_act("face.forget", "Forget my face", confirm="Remove your registered face? You can register it again."))
    return {"status": status, "detail": detail, "items": items, "actions": acts,
            "jobs": ["face_download", "face_enrol", "face_test"],
            "optional": True,
            "note": "Optional. Without it G.I.L. simply asks for your password. The face picture is never kept — "
                    "only a list of numbers that describes it, on this Mac only."}


def _step_brain(st: dict) -> dict:
    key = secrets.get("GROQ_API_KEY")
    if key:
        return {"status": DONE, "detail": f"Groq key saved ({secrets.mask(key)}).",
                "actions": [_act("brain.check", "Check it works now"),
                            _act("brain.remove", "Remove the key", confirm="Remove the key? G.I.L. can't think without one.")],
                "jobs": ["brain_check"]}
    spec = secrets.KEYS["GROQ_API_KEY"]
    return {"status": TODO,
            "detail": "G.I.L. thinks using a free service called Groq. You need a key (a long password for the service):\n"
                      "1) Press “Open the Groq website”.  2) Sign in with Google (free).  3) Press “Create API key”, give it any name.\n"
                      "4) Press “Copy”, come back here and paste it below.",
            "fields": [_field("key", "Paste the Groq key here", "password", placeholder="gsk_…",
                              hint="It starts with gsk_ . It stays on this Mac.")],
            "actions": [_act("brain.open", "Open the Groq website", fields=False),
                        _act("brain.save", "Save and test the key", True, fields=True)],
            "links": [{"label": "console.groq.com/keys", "href": spec["url"], "external": True}]}


def _step_voice(st: dict) -> dict:
    on = bool(_config_get("voice_enabled", True))
    voice_ok = st.get("voice_ok")
    mic = permissions.status("microphone")
    items = [{"label": "G.I.L. speaks", "status": DONE if (on and voice_ok) else (FAIL if voice_ok is False else (INFO if not on else TODO)),
              "detail": "voice is switched off" if not on else
                        {True: "you heard it", False: "you said you didn't hear it", None: "not tested yet"}[voice_ok]},
             {"label": "G.I.L. hears you", "status": DONE if st.get("mic_ok") else (FAIL if st.get("mic_ok") is False else TODO),
              "detail": {True: "your voice came through", False: "no sound came through — see the note below", None: "not tested yet"}[st.get("mic_ok")]},
             {"label": "Microphone permission", "status": DONE if mic == permissions.GRANTED else TODO,
              "detail": "allowed" if mic == permissions.GRANTED else "not allowed yet (next steps ask for it)"}]
    done = (on and voice_ok is True and st.get("mic_ok") is True) or (not on and st.get("mic_ok") is True)
    fields = [_field("voice_enabled", "G.I.L.'s voice", "select", value="on" if on else "off",
                     options=[("on", "Speak out loud"), ("off", "Silent — text only")]),
              _field("tts_voice", "Voice", "select", value=str(_config_get("tts_voice", VOICES[0][0])), options=VOICES,
                     hint="A different voice takes effect the next time G.I.L. starts.")]
    return {"status": DONE if done else TODO,
            "detail": "1) Press “Make G.I.L. speak” and listen.  2) Press “Test my microphone” and say a sentence (for example "
                      "“Hello G.I.L.”) for three seconds.  macOS will ask to allow the microphone: choose Allow.",
            "items": items, "fields": fields,
            "actions": [_act("voice.say", "Make G.I.L. speak", True), _act("voice.heard_yes", "I heard it"),
                        _act("voice.heard_no", "I didn't hear it"),
                        _act("voice.mic", "Test my microphone", True), _act("voice.save", "Save voice choices", fields=True)],
            "jobs": ["voice_say", "voice_mic"], "optional": True,
            "note": "If you hear nothing: raise the Mac's volume and check that no headphones are connected by mistake."}


PERMISSIONS = [("camera", "Camera", "to see your face and your hand", True),
               ("microphone", "Microphone", "to hear you", True),
               ("accessibility", "Accessibility", "to move the pointer, press play/next, lock the screen and type for you", True),
               ("screen", "Screen Recording", "only to read what is on your screen when you ask", False),
               ("input", "Input Monitoring", "only for the shortcuts Ctrl+Shift+G / C / S", False),
               ("automation", "Automation", "only to control other apps (Spotify, Music, Finder)", False)]


def permission_items() -> list[dict]:
    items = []
    for kind, title, why, needed in PERMISSIONS:
        state = permissions.status(kind)
        ok = state == permissions.GRANTED
        label = {permissions.NOT_ASKED: "not asked yet", permissions.DENIED: "switched off",
                 permissions.RESTRICTED: "blocked by a restriction", permissions.UNKNOWN: "can't be read here"}.get(state, state)
        items.append({"kind": kind, "label": title + ("" if needed else " (optional)"),
                      "status": DONE if ok else (TODO if needed else INFO),
                      "detail": ("allowed — " if ok else label + " — ") + why,
                      "buttons": [{"id": f"perm.{verb}:{kind}", "label": label} for verb, label in permissions.button_verbs(kind, state)]})
    return items


def _step_permissions(st: dict) -> dict:
    items = permission_items()
    need = [i for i in items if i["status"] == TODO]
    return {"status": DONE if not need else TODO,
            "detail": ("Everything G.I.L. needs is allowed." if not need else
                       "macOS keeps the keys. For each item below press “Ask for access” and then Allow in the box macOS shows. "
                       "If a box doesn't appear, press “Open the Settings page”, find “" + permissions.host_name() +
                       "” in the list and switch it on. Not in the list? Press “Show " + permissions.host_name() +
                       " in Finder” and drag it into the list. Switched on but still not working? Press “Start over for this one”. "
                       "After switching something on, macOS may ask you to quit and reopen G.I.L. — do that, and this guide will still be here."),
            "perm_items": items,
            "note": "You can change any of these later in System Settings → Privacy & Security."}


def _step_gestures(st: dict) -> dict:
    prefs = _gesture_prefs()
    done = bool(prefs.get("setup_done"))
    return {"status": DONE if done else TODO, "optional": True,
            "detail": "Gestures let you control the Mac with your hand: volume, play/pause, lock the screen, open your favourite sites. "
                      "Choose what each gesture does on the gesture page, then turn the camera on.",
            "items": [{"label": "Gestures chosen", "status": DONE if done else TODO,
                       "detail": "done" if done else "open the gesture page and press “Finish”"}],
            "fields": [_field("startup", "When G.I.L. opens", "select", value=str(prefs.get("startup") or "ask"),
                              options=[("ask", "Ask me if I want gestures on"), ("on", "Turn gestures on automatically"),
                                       ("off", "Keep gestures off until I switch them on")])],
            "actions": [_act("gestures.save", "Save this choice", fields=True), _act("gestures.start", "Turn the camera on for a test", True),
                        _act("gestures.stop", "Turn gestures off")],
            "links": [{"label": "Choose what each gesture does", "href": "/?setup=1"},
                      {"label": "Open the camera self-check", "href": "/check"}]}


def _step_login(st: dict) -> dict:
    on = launchd.is_enabled()
    return {"status": DONE if on else TODO, "optional": True,
            "detail": ("G.I.L. opens by itself when you log in to the Mac." if on else
                       "So G.I.L. is always there, let it open when you log in. macOS will show a small note that G.I.L. "
                       "can run in the background — that is normal. You can quit G.I.L. any time from the ◈ in the menu bar."),
            "actions": [_act("login.disable", "Don't open it automatically")] if on else [_act("login.enable", "Open G.I.L. when I log in", True)]}


def _step_google(st: dict) -> dict:
    g = _google_files()
    em = str(profile().get("email") or "")
    items = [{"label": "Google permission file", "status": DONE if g["credentials"] else TODO,
              "detail": "found" if g["credentials"] else "not here yet — " + HELPER + " sends you a file called gmail_credentials.json"},
             {"label": "Gmail", "status": DONE if g["gmail"] else TODO, "detail": "connected" if g["gmail"] else "not connected"},
             {"label": "Google Calendar", "status": DONE if g["calendar"] else TODO, "detail": "connected" if g["calendar"] else "not connected"}]
    acts = []
    if not g["credentials"]:
        acts.append(_act("google.import_file", "Choose the file you were sent", True))
    else:
        acts.append(_act("google.gmail", "Connect Gmail", not g["gmail"]))
        acts.append(_act("google.calendar", "Connect Calendar", not g["calendar"]))
    detail = ("G.I.L. can read your unread mail aloud and tell you what is in your calendar. This is optional.\n"
              "1) Save the file you were sent (gmail_credentials.json) somewhere, e.g. the Desktop.  2) Press “Choose the file”.  "
              "3) Press “Connect Gmail”: your browser opens, sign in with " + (em or "your Google account") + " and press Allow. "
              "If Google says the app isn't verified, press “Advanced” → “Go to … (unsafe)” — it is G.I.L.'s own Google app, and your "
              "address must have been added to its test list.")
    return {"status": DONE if (g["gmail"] and g["calendar"]) else TODO, "optional": True, "detail": detail, "items": items,
            "actions": acts, "jobs": ["google_gmail", "google_calendar"],
            "fields": [] if g["credentials"] else [_field("json", "…or paste the file's contents here", "textarea",
                                                          hint="Open the file in TextEdit, select everything, copy, paste.")],
            "extra_actions": [] if g["credentials"] else [_act("google.import_text", "Use the pasted text", fields=True)]}


def _step_extras(st: dict) -> dict:
    keys = []
    for k, spec in secrets.KEYS.items():
        if k == "GROQ_API_KEY":
            continue
        val = secrets.get(k)
        keys.append({"name": k, "label": spec["label"], "what": spec["what"], "url": spec["url"], "set": bool(val),
                     "masked": secrets.mask(val) if val else ""})
    have = sum(1 for k in keys if k["set"])
    return {"status": INFO, "optional": True,
            "detail": "Everything here is optional. Add a key only if you want that ability; G.I.L. works without them. "
                      f"{have} added so far.",
            "keys": keys}


def _step_finish(st: dict) -> dict:
    return {"status": DONE if st.get("complete") else TODO,
            "detail": "",
            "fields": [_field("helper_email", "Send problem reports to (optional)", "text", value=str(st.get("helper_email") or ""),
                              hint="If something doesn't work, “Send a problem report” makes one file and opens an email to this address, "
                                   "ready to send. Ask " + HELPER + " which address to use. You can leave this empty.",
                              placeholder="name@example.com")],
            "actions": [_act("finish.complete", "Start using G.I.L.", True), _act("finish.contact", "Save this address", fields=True),
                        _act("finish.send_report", "Send a problem report"), _act("finish.report", "Copy the report")]}


_BUILDERS = {"welcome": _step_welcome, "you": _step_you, "account": _step_account, "face": _step_face,
             "brain": _step_brain, "voice": _step_voice, "permissions": _step_permissions, "gestures": _step_gestures,
             "login": _step_login, "google": _step_google, "extras": _step_extras, "finish": _step_finish}


def _step(step_id: str, st: dict) -> dict:
    title, blurb = next((t, b) for i, t, b in STEPS if i == step_id)
    try:
        data = _BUILDERS[step_id](st)
    except Exception as exc:
        log.warning("setup step %s failed", step_id, exc_info=True)
        data = {"status": FAIL, "detail": f"This step couldn't be read ({type(exc).__name__}). Press “Copy the report” on the last step."}
    data.update({"id": step_id, "title": title, "blurb": blurb, "required": step_id in REQUIRED})
    if step_id in (st.get("skipped") or []) and data["status"] in (TODO, INFO):
        data["status"] = SKIPPED
    return data


# ── what the page gets ──────────────────────────────────────────────────────────

def required_missing(steps: list[dict] | None = None) -> list[str]:
    steps = steps if steps is not None else [_step(i, _load()) for i in REQUIRED]
    return [s["title"] for s in steps if s["id"] in REQUIRED and s["status"] != DONE]


def needs_setup() -> bool:
    """True until the person has finished the setup (and as long as a required piece is missing)."""
    st = _load()
    if not st.get("complete"):
        return True
    return bool(required_missing())


def next_step(steps: list[dict]) -> str:
    """The first step that still needs something (the last step when everything before it is done)."""
    for s in steps:
        if s["id"] == "finish":
            break
        if s["status"] in (TODO, FAIL):
            return s["id"]
    return "finish"


def state() -> dict:
    st = _load()
    steps = [_step(i, st) for i in STEP_IDS]
    current = st.get("current") if st.get("current") in STEP_IDS else next_step(steps)
    with _lock:
        jobs = {k: dict(v) for k, v in _jobs.items()}
    return {"steps": steps, "current": current, "complete": bool(st.get("complete")),
            "missing": required_missing(steps), "user": name(), "host": permissions.host_name(),
            "jobs": jobs, "needs_setup": needs_setup()}


def goto(step_id: str) -> dict:
    if step_id not in STEP_IDS:
        return {"ok": False, "message": "That isn't a step."}
    _update(current=step_id)
    return {"ok": True}


def skip(step_id: str) -> dict:
    if step_id not in STEP_IDS or step_id in REQUIRED or step_id in ("welcome", "finish"):
        return {"ok": False, "message": "This step can't be skipped — G.I.L. needs it."}
    st = _load()
    skipped = sorted(set(st.get("skipped") or []) | {step_id})
    _update(skipped=skipped)
    return {"ok": True, "message": "Skipped. You can come back any time from the ◈ menu → Setup guide."}


def unskip(step_id: str) -> None:
    st = _load()
    if step_id in (st.get("skipped") or []):
        _update(skipped=[s for s in st["skipped"] if s != step_id])


# ── what the buttons do ─────────────────────────────────────────────────────────

def _res(ok: bool, message: str, **extra) -> dict:
    out = {"ok": bool(ok), "message": message}
    out.update(extra)
    return out


def _a_welcome_start(p: dict) -> dict:
    _update(started=True)
    return _res(True, "Let's begin.", goto="you")


def _a_you_save(p: dict) -> dict:
    ok, msg = save_profile(p.get("name", ""), p.get("language", "english"), p.get("email", ""))
    return _res(ok, msg, goto="account" if ok and not accounts.has_account() else None)


def _a_account_create(p: dict) -> dict:
    username = (p.get("username") or name()).strip()
    ok, msg = accounts.create_account(username, p.get("password", ""), p.get("confirm", ""))
    if ok:
        accounts.remember(username)
        if not name():
            save_profile(username)
    return _res(ok, msg, goto="face" if ok else None)


def _a_account_change(p: dict) -> dict:
    names = accounts.usernames()
    if not names:
        return _res(False, "There is no password yet — make one first.")
    if not accounts.sign_in(names[0], p.get("password", "")):
        return _res(False, "Your current password isn't right. If you have forgotten it, press “I forgot it — start a new one”.")
    ok, msg = accounts.set_password(names[0], p.get("new_password", ""), p.get("new_confirm", ""))
    return _res(ok, msg)


def _a_account_reset(p: dict) -> dict:
    names = accounts.usernames()
    if not names:
        return _res(False, "There is no password yet — make one first.")
    problem = accounts.new_password_problem(names[0], p.get("new_password", ""), p.get("new_confirm", ""))
    if problem:                                   # before macOS asks for anything: no point typing the Mac's password for nothing
        return _res(False, problem)
    ok, why = accounts.authorize_with_mac_password()
    if not ok:
        return _res(False, why)
    ok, msg = accounts.set_password(names[0], p.get("new_password", ""), p.get("new_confirm", ""))
    return _res(ok, msg)


def _a_account_test(p: dict) -> dict:
    names = accounts.usernames()
    who = accounts.sign_in(names[0], p.get("password", "")) if names else None
    return _res(bool(who), "That's right." if who else "That password doesn't match.")


def _face_download(report):
    from . import faceonnx
    return faceonnx.download_models(lambda done, total: report(
        f"Downloading… {done // 1000000} of {total // 1000000} MB" if total else f"Downloading… {done // 1000000} MB",
        (done / total) if total else None))


def _a_face_download(p: dict) -> dict:
    started = _run_job("face_download", _face_download)
    return _res(started, "Downloading the face files…" if started else "Already downloading.")


def _face_enrol(report):
    who = accounts.usernames()
    if not who:
        return False, "Make your password first (the step before this one)."
    if not _face_models():
        return False, "Download the face files first."
    report("Look at the camera…")
    import face_login
    ok = face_login.enroll_user(who[0])
    if ok:
        return True, "Your face is registered."
    return False, ("The camera page closed before your face was registered. Check that the camera is allowed for G.I.L. (the "
                   "“Mac permissions” step shows it), that nothing else is using the camera, and that there is light on your face — "
                   "then try again. If it keeps failing, press “Send a problem report” on the left.")


def _a_face_enrol(p: dict) -> dict:
    if not accounts.usernames():
        return _res(False, "Make your password first.")
    if not _face_models():
        return _res(False, "Download the face files first (button above).")
    started = _run_job("face_enrol", _face_enrol)
    return _res(started, "Opening the camera page…" if started else "That is already open.")


def _face_test(report):
    report("Look at the camera…")
    import face_login
    who = face_login.scan_for_user(timeout=20)
    if who:
        return True, f"I see you, {who}."
    return False, "I didn't recognise you. Try again with more light on your face, or register your face again."


def _a_face_test(p: dict) -> dict:
    if not _face_names():
        return _res(False, "Register your face first.")
    started = _run_job("face_test", _face_test)
    return _res(started, "Opening the camera page…" if started else "That is already open.")


def forget_face() -> bool:
    f = _data() / "face_embeddings.json"
    try:
        f.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    shutil.rmtree(_data() / "face_db", ignore_errors=True)
    return True


def _a_face_forget(p: dict) -> dict:
    ok = forget_face()
    return _res(ok, "Your face was removed." if ok else "I couldn't remove it.")


def _a_brain_open(p: dict) -> dict:
    ok = proc.run([proc.OPEN, secrets.KEYS["GROQ_API_KEY"]["url"]], 8)[0] == 0
    return _res(ok, "Opened the Groq website." if ok else "I couldn't open the browser. Go to console.groq.com/keys yourself.")


def _a_brain_save(p: dict) -> dict:
    key = (p.get("key") or "").strip().strip("\"'")
    ok, msg = secrets.check_format("GROQ_API_KEY", key)
    if not ok:
        return _res(False, msg)
    valid, vmsg = secrets.verify_groq(key)
    if not valid and not vmsg.startswith(secrets.UNREACHABLE):
        return _res(False, vmsg)
    saved, smsg = secrets.set("GROQ_API_KEY", key)
    if not saved:
        return _res(False, smsg)
    if not valid:
        return _res(True, "Saved — but I couldn't check it because I couldn't reach Groq. G.I.L. will tell you if it doesn't work.", goto="voice")
    return _res(True, "The key works and is saved.", goto="voice")


def _brain_check(report):
    key = secrets.get("GROQ_API_KEY")
    if not key:
        return False, "There is no key saved."
    report("Asking Groq…")
    ok, msg = secrets.verify_groq(key)
    return ok, msg


def _a_brain_check(p: dict) -> dict:
    started = _run_job("brain_check", _brain_check)
    return _res(started, "Checking…")


def _a_brain_remove(p: dict) -> dict:
    ok = secrets.remove("GROQ_API_KEY")
    return _res(ok, "The key was removed." if ok else "I couldn't remove it.")


def _a_voice_say(p: dict) -> dict:
    def say(report):
        if not _config_get("voice_enabled", True):
            return False, "G.I.L.'s voice is switched off. Choose “Speak out loud” below, press Save, then try again."
        report("Listen…")
        import voice
        who = name() or "there"
        ok = voice.speak(f"Hello {who}. This is G.I.L. Can you hear me?")
        return bool(ok), ("Did you hear it? Press “I heard it” or “I didn't hear it”." if ok else
                          "I couldn't make a sound. Check the Mac's volume and that no headphones are connected by mistake.")
    started = _run_job("voice_say", say)
    return _res(started, "Speaking…" if started else "Already speaking.")


def _a_voice_heard(yes: bool):
    def fn(p: dict) -> dict:
        _update(voice_ok=yes)
        return _res(True, "Great." if yes else "OK. Raise the Mac's volume, unplug headphones, and press “Make G.I.L. speak” again. "
                                                 "If it still fails, send the report to " + HELPER + ".")
    return fn


def mic_test(report=lambda m="", p=None: None, seconds: float = 3.0, recorder=None, transcribe=None) -> tuple[bool, str]:
    """Listen for a few seconds and say whether sound came through."""
    try:
        import numpy as np
        if recorder is None:
            import sounddevice as sd

            def recorder(secs):
                data = sd.rec(int(secs * 16000), samplerate=16000, channels=1, dtype="float32")
                sd.wait()
                return data.flatten()
    except Exception as exc:
        return False, f"The microphone part of the app didn't load ({type(exc).__name__}). Send the report to {HELPER}."
    report(f"Say something now — I'm listening for {seconds:g} seconds…")
    try:
        data = recorder(seconds)
    except Exception as exc:
        return False, (f"I couldn't open the microphone ({type(exc).__name__}). Allow the microphone in System Settings → "
                       "Privacy & Security → Microphone, then try again.")
    peak = float(np.max(np.abs(data))) if len(data) else 0.0
    if peak < 0.01:
        state = permissions.status("microphone")
        extra = (" The microphone isn't allowed yet: allow it in the Mac permissions step." if state != permissions.GRANTED else
                 " Check System Settings → Sound → Input and speak closer to the Mac.")
        return False, "I heard only silence." + extra
    heard = ""
    try:
        if transcribe is None and secrets.get("GROQ_API_KEY"):
            import ears
            transcribe = ears._transcribe
        if transcribe is not None:
            heard = (transcribe(data) or "").strip()
    except Exception:
        heard = ""
    if heard:
        return True, f"Your microphone works. I understood: “{heard}”."
    return True, "Your microphone works (I heard you, though I couldn't turn it into words — that needs the Groq key and internet)."


def _a_voice_mic(p: dict) -> dict:
    def run(report):
        ok, msg = mic_test(report)
        _update(mic_ok=ok)
        return ok, msg
    started = _run_job("voice_mic", run)
    return _res(started, "Listening…" if started else "Already listening.")


def _a_voice_save(p: dict) -> dict:
    on = str(p.get("voice_enabled", "on")) != "off"
    voice_name = str(p.get("tts_voice") or VOICES[0][0])
    if voice_name not in [v for v, _ in VOICES]:
        return _res(False, "I don't know that voice.")
    ok = _config_set("voice_enabled", on) and _config_set("tts_voice", voice_name)
    try:
        import sys
        mod = sys.modules.get("voice")
        if mod is not None:
            mod.EDGE_TTS_VOICE = voice_name
            if not on:
                mod.stop_speaking()
    except Exception:
        pass
    return _res(ok, "Saved." if ok else "I couldn't save that.")


def _a_perm_request(arg: str) -> dict:
    return checks.api_do(f"request:{arg}")


def _a_perm_settings(arg: str) -> dict:
    return checks.api_do(f"settings:{arg}")


def _a_perm_finder(arg: str) -> dict:
    return checks.api_do(f"finder:{arg}")


def _a_perm_reset(arg: str) -> dict:
    return checks.api_do(f"reset:{arg}")


def _a_gestures_save(p: dict) -> dict:
    try:
        import gesture_catalog
        gesture_catalog.set_pref("startup", p.get("startup") or "ask")
        return _res(True, "Saved.")
    except Exception as exc:
        return _res(False, str(exc))


def _a_gestures(arg: str) -> dict:
    return checks.api_do(f"gestures:{arg}")


def _a_login_enable(p: dict) -> dict:
    ok, msg = launchd.enable()
    return _res(ok, msg, goto="google" if ok else None)


def _a_login_disable(p: dict) -> dict:
    ok, msg = launchd.disable()
    return _res(ok, msg)


def valid_oauth_client(data) -> tuple[bool, str]:
    """Is this the file Google gives for a desktop app?"""
    if not isinstance(data, dict):
        return False, "That isn't a Google credentials file."
    block = data.get("installed")
    if not isinstance(block, dict):
        if isinstance(data.get("web"), dict):
            return False, "This file is for a website, not for an app on a computer. Ask " + HELPER + " for the “desktop app” one."
        return False, "That isn't a Google credentials file (it should mention “installed”)."
    if not block.get("client_id") or not block.get("client_secret"):
        return False, "The file is missing its client id or secret. Ask " + HELPER + " to send it again."
    return True, ""


def install_google_credentials(text: str) -> tuple[bool, str]:
    try:
        data = json.loads(text)
    except ValueError:
        return False, "That isn't the right kind of file (it should start with { and be one block of text)."
    ok, msg = valid_oauth_client(data)
    if not ok:
        return False, msg
    dest = _data() / "gmail_credentials.json"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(data), encoding="utf-8")
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
    except OSError as exc:
        return False, f"I couldn't save it ({exc.strerror or exc})."
    return True, "Google permission file saved. Now press “Connect Gmail”."


def choose_file(prompt: str) -> str:
    """The Mac's own file chooser; '' if the person cancels."""
    safe = prompt.replace('"', "'")
    rc, out, _ = proc.osascript(f'POSIX path of (choose file with prompt "{safe}")', 300)
    return out.strip() if rc == 0 else ""


def _a_google_import_file(p: dict) -> dict:
    path = p.get("path") or choose_file("Choose the Google credentials file you were sent (gmail_credentials.json)")
    if not path:
        return _res(False, "No file chosen.")
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return _res(False, "I couldn't read that file. Is it the right one?")
    ok, msg = install_google_credentials(text)
    return _res(ok, msg)


def _a_google_import_text(p: dict) -> dict:
    ok, msg = install_google_credentials(p.get("json", ""))
    return _res(ok, msg)


def _google_job(which: str):
    def run(report):
        report("Your browser will open — sign in and press Allow…")
        if which == "gmail":
            import gmail_recap as mod
        else:
            import gcalendar as mod
        ok = mod.authorize()
        if ok:
            return True, "Connected."
        return False, ("It didn't connect. Make sure you signed in with the Google account that was added for you, pressed Allow, and that "
                       "the internet works. Then try again.")
    return run


def _a_google(which: str):
    def fn(p: dict) -> dict:
        if not _google_files()["credentials"]:
            return _res(False, "Choose the Google permission file first.")
        started = _run_job(f"google_{which}", _google_job(which))
        return _res(started, "Opening your browser…" if started else "Already connecting.")
    return fn


def _a_extras_save(p: dict) -> dict:
    nm = str(p.get("name") or "")
    if nm not in secrets.KEYS or nm == "GROQ_API_KEY":
        return _res(False, "I don't keep that one.")
    ok, msg = secrets.set(nm, str(p.get("value") or ""))
    return _res(ok, f"{secrets.KEYS[nm]['label']} saved." if ok else msg)


def _a_extras_remove(p: dict) -> dict:
    nm = str(p.get("name") or "")
    if nm not in secrets.KEYS or nm == "GROQ_API_KEY":
        return _res(False, "I don't keep that one.")
    ok = secrets.remove(nm)
    return _res(ok, "Removed." if ok else "I couldn't remove it.")


def _a_finish_complete(p: dict) -> dict:
    missing = required_missing()
    if missing:
        return _res(False, "Before starting, finish: " + ", ".join(missing) + ".", goto=_first_missing())
    _update(complete=True, completed_at=time.time())
    for fn in list(_on_complete):
        try:
            fn()
        except Exception:
            log.warning("a set-up completion hook failed", exc_info=True)
    return _res(True, "All set. G.I.L. is starting.")


def _first_missing() -> str:
    st = _load()
    for i in REQUIRED:
        if _step(i, st)["status"] != DONE:
            return i
    return "finish"


def _a_finish_report(p: dict) -> dict:
    return _res(True, "Copied.", report=checks.report_text())


def saved_value(key: str):
    """Something the person typed in the setup (such as the address problem reports go to), or None."""
    return _load().get(key)


def _a_finish_contact(p: dict) -> dict:
    address = str(p.get("helper_email") or "").strip()
    if address and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        return _res(False, "That doesn't look like an email address (it should look like name@example.com).")
    _update(helper_email=address)
    return _res(True, "Saved. “Send a problem report” will now open an email to " + address + "." if address else
                "Saved. Problem reports won't open an email; you will paste them into a message yourself.")


def _a_finish_send_report(p: dict) -> dict:
    from . import report
    res = report.send(str(p.get("note") or ""))
    return _res(res["ok"], res["message"])


_ACTIONS = {
    "welcome.start": _a_welcome_start, "you.save": _a_you_save, "account.create": _a_account_create,
    "account.test": _a_account_test, "account.change": _a_account_change, "account.reset": _a_account_reset, "face.download": _a_face_download, "face.enrol": _a_face_enrol,
    "face.test": _a_face_test, "face.forget": _a_face_forget, "brain.open": _a_brain_open,
    "brain.save": _a_brain_save, "brain.check": _a_brain_check, "brain.remove": _a_brain_remove,
    "voice.say": _a_voice_say, "voice.heard_yes": _a_voice_heard(True), "voice.heard_no": _a_voice_heard(False),
    "voice.mic": _a_voice_mic, "voice.save": _a_voice_save, "gestures.save": _a_gestures_save,
    "login.enable": _a_login_enable, "login.disable": _a_login_disable,
    "google.import_file": _a_google_import_file, "google.import_text": _a_google_import_text,
    "google.gmail": _a_google("gmail"), "google.calendar": _a_google("calendar"),
    "extras.save": _a_extras_save, "extras.remove": _a_extras_remove,
    "finish.complete": _a_finish_complete, "finish.report": _a_finish_report, "finish.contact": _a_finish_contact,
    "finish.send_report": _a_finish_send_report,
}
_ARG_ACTIONS = {"perm.request": _a_perm_request, "perm.settings": _a_perm_settings, "perm.finder": _a_perm_finder,
                "perm.reset": _a_perm_reset, "gestures": _a_gestures}


def do(action_id: str, payload: dict | None = None) -> dict:
    """Run one button. Never raises: the page always gets {ok, message}."""
    payload = payload if isinstance(payload, dict) else {}
    action_id = str(action_id or "")
    try:
        fn = _ACTIONS.get(action_id)
        if fn is not None:
            return fn(payload)
        base, _, arg = action_id.partition(":")
        if base in _ARG_ACTIONS and arg:
            return _ARG_ACTIONS[base](arg)
        if action_id in ("gestures.start", "gestures.stop"):
            return _a_gestures("on" if action_id.endswith("start") else "off")
        return _res(False, "I don't know that button.")
    except Exception as exc:
        log.warning("setup action %s failed", action_id, exc_info=True)
        return _res(False, f"That didn't work: {type(exc).__name__}: {exc}")


# ── for the self-check page and the report ─────────────────────────────────────

_CHECK_STATUS = {DONE: checks.OK, TODO: checks.TODO, FAIL: checks.FAIL, SKIPPED: checks.INFO, INFO: checks.INFO}


def _check_for(step_id: str):
    def check():
        step = _step(step_id, _load())
        status = _CHECK_STATUS.get(step["status"], checks.INFO)
        if status == checks.TODO and step_id not in REQUIRED:
            status = checks.WARN
        detail = step["detail"].split("\n")[0]
        items = step.get("items") or []
        if items and step["status"] != DONE:
            detail = "; ".join(f"{i['label']}: {i['detail']}" for i in items if i.get("status") != INFO)[:300] or detail
        return checks.Result(f"setup_{step_id}", "Your setup", step["title"], status, detail,
                             "Open the ◈ menu → Setup guide… and do this step." if status in (checks.TODO, checks.WARN) else "")
    return check


def register_checks() -> None:
    for order, step_id in enumerate(("you", "account", "face", "brain", "voice", "login", "google"), start=1000):
        checks.register(f"setup_{step_id}", "Your setup", _check_for(step_id), order)

    def perms_extra():
        out = []
        for kind, title, why, needed in PERMISSIONS:
            if kind in ("camera", "accessibility", "screen"):
                continue                                            # already in the built-in list
            out.append(checks._perm_result(kind, title, why, needed))
        return out
    checks.register("perm_more", "Permissions", perms_extra, 55)


def api() -> dict:
    return {"setup_state": state, "setup_do": do, "setup_goto": goto, "setup_skip": skip,
            "mac_send_report": checks.api_send_report}


def pages() -> dict:
    return {"/setup": PAGE}


register_checks()
