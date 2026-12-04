"""
The real conversation engine talking through the real MacWindow, in a process that pretends to be a Mac (tests/mac_pretend.py),
with a throw-away data folder, a scripted "brain" and no real commands (every call to a Mac program is recorded, not run).
Run by tests/test_mac_engine.py as:  python -I tests/mac_engine_sim.py <project folder>
Prints one line of JSON with what happened, for the test to check.
"""
import json, os, sys, tempfile, threading, time

ROOT = sys.argv[1]
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.chdir(ROOT)

tmp = tempfile.mkdtemp(prefix="gil_engine_sim_")
os.environ.update(GIL_DATA_DIR=tmp, GIL_LOG_DIR=tmp, GIL_USER="Dad")
os.environ.pop("GROQ_API_KEY", None)

import mac_pretend
mac_pretend.pretend()

result = {"errors": []}
try:
    from mac import proc, shell
    calls = []
    proc.run = lambda cmd, timeout=10.0, input_text=None: (calls.append([str(c) for c in cmd]) or (0, "", ""))
    proc.spawn = lambda cmd: calls.append([str(c) for c in cmd]) or True

    opened, notes = [], []
    win = shell.MacWindow("Dad", opener=lambda t: opened.append(t) or True,
                          notifier=lambda t, m: notes.append((t, m)), quit_fn=lambda: None)
    chat = []
    original = win.add_chat_message
    win.add_chat_message = lambda text, who="gil", *a, **k: (chat.append((who, str(text))), original(text, who, *a, **k))[1]
    states = []
    win.on_state(states.append)

    import ears, voice
    spoken = []
    voice.speak = lambda text, *a, **k: spoken.append(text) or True
    ears.listen_forever = lambda *a, **k: None               # the microphone loop: nothing to listen to here
    ears.start_clap_detector = lambda *a, **k: None

    from conversation_engine import ConversationEngine
    engine = ConversationEngine(username="Dad", window=win)
    engine.start()                                            # the real wiring: greeting, reminders, hotkeys, error watcher…
    for _ in range(100):                                      # the greeting is spoken a moment later, on its own thread
        if spoken:
            break
        time.sleep(0.1)
    time.sleep(0.3)
    result["greeting"] = list(spoken)
    result["engine_wired"] = {"chat_send": callable(getattr(win, "_chat_send_fn", None)),
                              "engine": getattr(win, "_engine", None) is engine}

    replies = [
        {"speech": "Owls can turn their heads almost three quarters of the way round.", "action": None, "target": ""},
        {"speech": "Opening that page for you.", "action": "open_url", "target": "https://example.com/owls"},
        {"speech": "", "action": None, "target": ""},
    ]
    seen = []

    def query(text, **kw):
        seen.append(text)
        return replies[len(seen) - 1]
    engine.brain.query = query

    engine._process_chat("tell me something about owls")
    result["after_question"] = {"chat": list(chat), "spoken": list(spoken)}
    engine._last_spoke_at[0] = 0.0
    engine._process_chat("please show me a page about owls")
    for _ in range(100):                                      # the action runs on its own thread
        if any("example.com" in " ".join(c) for c in calls):
            break
        time.sleep(0.1)
    result["after_action"] = {"chat": list(chat), "spoken": list(spoken), "calls": [c for c in calls if "example.com" in " ".join(c)]}
    engine._last_spoke_at[0] = 0.0
    engine._process_chat("hmm")                              # an empty answer must not crash or speak
    result["states"] = states[-6:]
    result["brain_saw"] = seen
    result["username"] = engine.username
    result["notes"] = notes
    # nothing may have been written outside the throw-away folder
    result["wrote_here"] = sorted(os.listdir(tmp))[:30]
    import gilplat
    result["data_dir_is_the_given_one"] = (str(gilplat.data_dir()) == tmp and str(gilplat.log_dir()) == tmp)
except BaseException as exc:                                  # noqa: BLE001
    import traceback
    result["errors"].append(traceback.format_exc())
finally:
    try:
        win._do_quit()
    except Exception:
        pass
print(json.dumps(result, default=str))
sys.stdout.flush()
os._exit(0)
