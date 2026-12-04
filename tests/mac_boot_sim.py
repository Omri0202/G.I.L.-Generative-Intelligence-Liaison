"""
The whole Mac app starting up, in a process that pretends to be a Mac (tests/mac_pretend.py): the real run_menu_app(), the real
hub web server, the real sign-in and session, the real conversation engine and the real setup guide. Only these are faked:
the menu-bar library (rumps), file locking, the microphone loop, speech, and every Mac program (recorded, never run).
Run by tests/test_mac_boot.py as:  python -I tests/mac_boot_sim.py <project folder> first|returning
  first      a brand-new Mac: nothing set up — the setup guide must open by itself
  returning  everything set up and the person signed in a minute ago — G.I.L. must start and greet them
Prints one line of JSON with what happened.
"""
import json, os, sys, tempfile, threading, time, types, urllib.request

ROOT, SCENARIO = sys.argv[1], sys.argv[2]
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.chdir(ROOT)

tmp = tempfile.mkdtemp(prefix="gil_boot_sim_")
os.environ.update(GIL_DATA_DIR=tmp, GIL_LOG_DIR=tmp)
for k in ("GIL_USER", "GROQ_API_KEY", "GIL_SMOKE_SECONDS"):
    os.environ.pop(k, None)

import mac_pretend
mac_pretend.pretend()

result = {"errors": [], "scenario": SCENARIO}
try:
    fcntl = types.ModuleType("fcntl")
    fcntl.LOCK_EX, fcntl.LOCK_NB, fcntl.flock = 2, 4, lambda handle, how: None
    sys.modules["fcntl"] = fcntl

    from mac import native, proc
    calls = []
    proc.run = lambda cmd, timeout=10.0, input_text=None: (calls.append([str(c) for c in cmd]) or (0, "", ""))
    proc.spawn = lambda cmd: calls.append([str(c) for c in cmd]) or True

    spoken = []
    import ears, voice
    voice.speak = lambda text, *a, **k: spoken.append(text) or True
    ears.listen_forever = lambda *a, **k: None
    ears.start_clap_detector = lambda *a, **k: None

    menus, titles = [], []

    class Rumps:
        """Just enough of `rumps`; App.run() ticks the app's timer until the scenario has what it wants."""
        class MenuItem:
            def __init__(self, title, callback=None):
                self.title, self.callback, self.hidden = title, callback, False

        class Timer:
            all = []

            def __init__(self, callback, interval):
                self.callback = callback
                Rumps.Timer.all.append(self)

            def start(self):
                pass

        class App:
            def __init__(self, name, title=None, quit_button="Quit", **kw):
                self.name, self.title, self.menu = name, title, None
                Rumps.the_app = self

            def run(self):
                deadline = time.time() + 40
                while time.time() < deadline:
                    for t in list(Rumps.Timer.all):
                        t.callback(None)
                    titles.append(self.title)
                    if Rumps.finished():
                        break
                    time.sleep(0.3)

        the_app = None
        quits = 0

        @staticmethod
        def quit_application():
            Rumps.quits += 1

        @staticmethod
        def finished():
            return False

    native.override("rumps", Rumps)

    from mac import accounts, secrets, session as session_mod, setup_flow
    import auth
    if SCENARIO == "returning":
        auth.initialize_database()
        ok, msg = accounts.create_account("Dad", "correct horse 42", "correct horse 42")
        assert ok, msg
        accounts.remember("Dad")                            # signed in a minute ago
        setup_flow.save_profile("Dad", "english")
        ok, msg = secrets.set("GROQ_API_KEY", "gsk_" + "k" * 44)
        result["key_saved"] = ok
        result["setup_complete_call"] = setup_flow.do("finish.complete", {}).get("ok")

    seen_state = {}

    def finished():
        sess_state = getattr(session_mod, "_last_session", None)
        if SCENARIO == "first":
            return any("/setup" in " ".join(c) for c in calls)
        s = session_mod._last_session
        seen_state["state"] = getattr(s, "state", None)
        if s and s.state == session_mod.RUNNING:
            return bool(spoken)                       # the greeting comes a moment after the session starts running
        return bool(s) and s.state in (session_mod.FAILED, session_mod.SIGNED_OUT)
    Rumps.finished = staticmethod(finished)

    # remember the session object the app creates
    original_init = session_mod.Session.__init__

    def init(self, *a, **k):
        original_init(self, *a, **k)
        session_mod._last_session = self
    session_mod.Session.__init__ = init
    session_mod._last_session = None

    from mac import app as mac_app
    code = mac_app.run_menu_app([])
    result["exit_code"] = code
    s = session_mod._last_session
    result["session_state"] = getattr(s, "state", None)
    result["session_error"] = getattr(s, "error", "")
    result["menu_titles"] = [t for t in titles if t][-3:]
    result["spoken"] = list(spoken)
    result["opened"] = [c for c in calls if len(c) > 1 and c[0].endswith("open")]
    result["needs_setup"] = setup_flow.needs_setup()

    # the web server the app started: serve the setup page and answer its questions, like the browser would
    import gesture_hub
    for _ in range(150):                                   # the app starts the web server on its own thread
        if getattr(gesture_hub, "_port", 0):
            break
        time.sleep(0.1)
    port = getattr(gesture_hub, "_port", 0)
    result["hub_port"] = bool(port)
    import traceback as _tb
    frames = sys._current_frames()
    result["hub_state"] = {"httpd": getattr(gesture_hub, "_httpd", None) is not None,
                           "threads": sorted(t.name for t in threading.enumerate()),
                           "hub_thread_stack": [l.strip() for t in threading.enumerate() if t.name == "GIL-Hub"
                                                for l in _tb.format_stack(frames[t.ident])[-3:]]}
    try:                                                   # what the app's own log says about the hub, for a failing run
        with open(os.path.join(tmp, "gil.log"), encoding="utf-8", errors="replace") as fh:
            result["log_tail"] = [l.rstrip()[:200] for l in fh.readlines() if "hub" in l.lower() or "ERROR" in l][-12:]
    except OSError:
        result["log_tail"] = []
    if port:
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/setup", timeout=10)
        body = page.read().decode("utf-8")
        result["setup_page"] = {"status": page.status, "has_title": "Set up G.I.L." in body}
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api", method="POST",
                                     data=json.dumps({"method": "setup_state", "args": []}).encode(),
                                     headers={"Content-Type": "application/json", "X-GIL": "1"})
        st = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))["result"]
        result["setup_steps"] = [(x["id"], x["status"]) for x in st["steps"]]
        result["setup_complete"] = st["complete"]
        for route in ("/check", "/"):
            try:
                result.setdefault("pages", {})[route] = urllib.request.urlopen(f"http://127.0.0.1:{port}{route}", timeout=10).status
            except Exception as exc:                         # noqa: BLE001
                result.setdefault("pages", {})[route] = repr(exc)[:120]
    result["files"] = sorted(os.listdir(tmp))[:40]
except BaseException as exc:                                   # noqa: BLE001
    import traceback
    result["errors"].append(traceback.format_exc())
print(json.dumps(result, default=str))
sys.stdout.flush()
os._exit(0)
