"""
Fakes for the macOS frameworks and commands, so the Mac code can be tested on any computer.
`Sys` swaps them in (mac.native overrides + a recording replacement for mac.proc.run) and puts everything back.
"""
import sys, os
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from unittest.mock import patch

from mac import native, permissions, proc


class FakeQuartz:
    kCGHIDEventTap = 0
    kCGEventLeftMouseDown, kCGEventLeftMouseUp = 1, 2
    kCGEventRightMouseDown, kCGEventRightMouseUp = 3, 4
    kCGEventMouseMoved, kCGEventLeftMouseDragged = 5, 6
    kCGMouseButtonRight = 1
    kCGMouseEventClickState = 1

    def __init__(self, screen=(1440, 900), loc=(100.0, 100.0), screen_ok=True):
        self.screen, self.loc, self.screen_ok = screen, loc, screen_ok
        self.events = []

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, d):
        return SimpleNamespace(size=SimpleNamespace(width=self.screen[0], height=self.screen[1]))

    def CGEventCreate(self, src):
        return {"kind": "probe"}

    def CGEventGetLocation(self, ev):
        return SimpleNamespace(x=self.loc[0], y=self.loc[1])

    def CGEventCreateMouseEvent(self, src, kind, pos, button):
        return {"kind": kind, "pos": pos, "button": button, "fields": {}}

    def CGEventSetIntegerValueField(self, ev, field, value):
        ev["fields"][field] = value

    def CGEventCreateKeyboardEvent(self, src, key, down):
        return {"key": key, "down": down, "flags": 0}

    def CGEventSetFlags(self, ev, flags):
        ev["flags"] = flags

    def CGEventPost(self, tap, ev):
        self.events.append(ev)

    def CGPreflightScreenCaptureAccess(self):
        return self.screen_ok

    def CGRequestScreenCaptureAccess(self):
        return self.screen_ok

    def kinds(self):
        return [e["kind"] for e in self.events if isinstance(e["kind"], int)]


class FakeApp:
    def __init__(self, pid, bundle="com.x", policy=0, hidden=False):
        self._pid, self._b, self._pol, self.hidden = pid, bundle, policy, hidden
        self.hide_calls = self.unhide_calls = 0

    def processIdentifier(self): return self._pid
    def bundleIdentifier(self): return self._b
    def activationPolicy(self): return self._pol
    def isHidden(self): return self.hidden

    def hide(self):
        self.hide_calls += 1
        self.hidden = True
        return True

    def unhide(self):
        self.unhide_calls += 1
        self.hidden = False
        return True


class FakeAppKit:
    NSSystemDefined = 14

    def __init__(self, apps=()):
        self._apps = list(apps)
        self.media_events = []
        outer = self

        class _WS:
            @staticmethod
            def sharedWorkspace():
                return SimpleNamespace(runningApplications=lambda: list(outer._apps))

        class _Ev:
            def __init__(self, data1, flags):
                self.data1, self.flags = data1, flags

            def CGEvent(self):
                return {"kind": "media", "data1": self.data1, "flags": self.flags}

        class _NSEvent:
            @staticmethod
            def otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                    t, loc, flags, ts, win, ctx, sub, data1, data2):
                outer.media_events.append((sub, data1))
                return _Ev(data1, flags)

        self.NSWorkspace, self.NSEvent = _WS, _NSEvent


class FakeAV:
    AVMediaTypeVideo, AVMediaTypeAudio = "vide", "soun"

    def __init__(self, video=3, audio=3, devices=1):
        self.state = {"vide": video, "soun": audio}
        self.requested = []
        outer = self

        class _Dev:
            @staticmethod
            def authorizationStatusForMediaType_(kind):
                return outer.state[kind]

            @staticmethod
            def requestAccessForMediaType_completionHandler_(kind, handler):
                outer.requested.append(kind)

            @staticmethod
            def devicesWithMediaType_(kind):
                return [object()] * devices

        self.AVCaptureDevice = _Dev


class FakeAppServices:
    def __init__(self, trusted=True):
        self.trusted = trusted
        self.kAXTrustedCheckOptionPrompt = "AXTrustedCheckOptionPrompt"

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXIsProcessTrustedWithOptions(self, opts):
        self.prompted = opts
        return self.trusted


class Sys:
    """with Sys(quartz=FakeQuartz(), av=FakeAV(), run={"osascript": (0, "out", "")}) as s: …"""

    def __init__(self, quartz=None, appkit=None, av=None, appsvc=None, rumps=None, foundation=None, run=None,
                 cg=None, ax_prompt=None):
        self.mods = {"Quartz": quartz, "AppKit": appkit, "AVFoundation": av, "ApplicationServices": appsvc,
                     "rumps": rumps, "Foundation": foundation}
        # The system library behind the pyobjc wrappers (reached with ctypes when a wrapper is missing). Faked too, so a test
        # never gets the answer of the real Mac it happens to run on: `cg` maps a CoreGraphics function name to True/False
        # (a name that is absent = this Mac has no such function); `ax_prompt` is what the Accessibility question answers.
        self.cg = cg or {}
        self.ax_prompt = ax_prompt
        self.script = run or {}
        self.calls = []
        self.spawned = []

    def _run(self, cmd, timeout=10.0, input_text=None):
        self.calls.append([str(c) for c in cmd])
        key = os.path.basename(str(cmd[0]))
        out = self.script.get(key, (0, "", ""))
        if callable(out):
            out = out(cmd)
        return out

    def _spawn(self, cmd):
        self.spawned.append([str(c) for c in cmd])
        return True

    def __enter__(self):
        native.reset()
        for k, v in self.mods.items():
            native.override(k, v)
        self._p = [patch.object(proc, "run", self._run), patch.object(proc, "spawn", self._spawn),
                   patch.object(permissions, "ASK_WAIT", 0.0),                       # (never wait for a person in a test)
                   patch.object(permissions, "_coregraphics_says", lambda name: self.cg.get(name)),
                   patch.object(permissions, "_ask_accessibility_with_the_system_library", lambda: self.ax_prompt)]
        for p in self._p:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self._p:
            p.stop()
        native.reset()

    def ran(self, name):
        return [c for c in self.calls if os.path.basename(c[0]) == name]
