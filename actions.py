"""
actions.py — Project G.I.L.
System automation: dynamic app launcher, credential-based sign-in,
web navigation, hardware diagnostics, and screen capture.
"""
from gilplat import data_dir as _gil_data

import os
import re
import glob
import json
import time
import ctypes
try:
    import winreg
except ImportError:        # not Windows (the Mac app)
    winreg = None
import subprocess
import webbrowser
import urllib.parse
import psutil
from datetime import datetime
from pathlib import Path

from gilplat import IS_MAC


def _desk():
    """The Mac desktop layer (mac/desktop.py). Only ever called on a Mac."""
    from mac import desktop
    return desktop


# ── Secure clipboard helpers (avoids keystroke logging) ───────────────────────

def _set_clipboard(text: str) -> None:
    if IS_MAC:
        _desk().clipboard_set(text)
        return
    CF_UNICODETEXT = 13
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    encoded = (text + "\0").encode("utf-16-le")
    h = k32.GlobalAlloc(0x0042, len(encoded))
    ptr = k32.GlobalLock(h)
    ctypes.memmove(ptr, encoded, len(encoded))
    k32.GlobalUnlock(h)
    u32.OpenClipboard(None)
    try:
        u32.EmptyClipboard()
        u32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        u32.CloseClipboard()


def _clear_clipboard() -> None:
    if IS_MAC:
        _desk().clipboard_clear()
        return
    u32 = ctypes.windll.user32
    u32.OpenClipboard(None)
    try:
        u32.EmptyClipboard()
    finally:
        u32.CloseClipboard()


# ── Personality helpers ───────────────────────────────────────────────────────

def _stubborn_speak(msg: str) -> None:
    """Speak a personality-driven error message without crashing if voice is unavailable."""
    try:
        from voice import speak
        speak(msg)
    except Exception:
        print(f"[G.I.L. ACTIONS] {msg}")


# ── Dynamic app index ─────────────────────────────────────────────────────────

_APP_INDEX: dict[str, str] = {}
_INDEX_BUILT = False


def _build_app_index() -> None:
    global _APP_INDEX, _INDEX_BUILT
    index = {}

    if IS_MAC:
        _APP_INDEX   = _desk().app_index()
        _INDEX_BUILT = True
        print(f"[G.I.L. ACTIONS] App index built: {len(_APP_INDEX)} entries.")
        return

    start_dirs = [
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%AppData%\Microsoft\Windows\Start Menu\Programs"),
    ]
    for base in start_dirs:
        for lnk in glob.glob(os.path.join(base, "**", "*.lnk"), recursive=True):
            name = os.path.splitext(os.path.basename(lnk))[0].lower()
            index[name] = lnk

    reg_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, reg_key) as key:
                i = 0
                while True:
                    try:
                        sub  = winreg.EnumKey(key, i)
                        name = sub.lower().replace(".exe", "")
                        with winreg.OpenKey(key, sub) as sk:
                            path, _ = winreg.QueryValueEx(sk, "")
                            if path and os.path.exists(path):
                                index[name] = path
                        i += 1
                    except OSError:
                        break
        except OSError:
            pass

    unreg = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, unreg) as key:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                    with winreg.OpenKey(key, sub) as sk:
                        try:
                            name, _ = winreg.QueryValueEx(sk, "DisplayName")
                            loc,  _ = winreg.QueryValueEx(sk, "InstallLocation")
                            if name and loc and os.path.isdir(loc):
                                index[name.lower()] = loc
                        except OSError:
                            pass
                    i += 1
                except OSError:
                    break
    except OSError:
        pass

    _APP_INDEX   = index
    _INDEX_BUILT = True
    print(f"[G.I.L. ACTIONS] App index built: {len(index)} entries.")


def _find_app(target: str) -> str | None:
    global _INDEX_BUILT
    if not _INDEX_BUILT:
        _build_app_index()

    t = target.lower().strip()

    if t in _APP_INDEX:
        return _APP_INDEX[t]

    for name, path in _APP_INDEX.items():
        if name.startswith(t) or t.startswith(name):
            return path

    for name, path in _APP_INDEX.items():
        if t in name or name in t:
            return path

    words = t.split()
    for name, path in _APP_INDEX.items():
        if any(w in name for w in words):
            return path

    return None


# ── Web app fallbacks ─────────────────────────────────────────────────────────

WEB_FALLBACKS = {
    "whatsapp":  "https://web.whatsapp.com",
    "gmail":     "https://mail.google.com",
    "youtube":   "https://youtube.com",
    "spotify":   "https://open.spotify.com",
    "netflix":   "https://netflix.com",
    "instagram": "https://instagram.com",
    "twitter":   "https://twitter.com",
    "x":         "https://twitter.com",
    "discord":   "https://discord.com/app",
    "github":    "https://github.com",
    "reddit":    "https://reddit.com",
    "linkedin":  "https://linkedin.com",
}

SIGNIN_URLS = {
    "gmail":     "https://accounts.google.com/signin",
    "google":    "https://accounts.google.com/signin",
    "youtube":   "https://accounts.google.com/signin",
    "github":    "https://github.com/login",
    "discord":   "https://discord.com/login",
    "instagram": "https://www.instagram.com/accounts/login/",
    "twitter":   "https://twitter.com/login",
    "x":         "https://twitter.com/login",
    "netflix":   "https://www.netflix.com/login",
    "spotify":   "https://accounts.spotify.com/login",
    "outlook":   "https://login.live.com",
    "microsoft": "https://login.live.com",
    "linkedin":  "https://www.linkedin.com/login",
}


# ── Public dispatch ───────────────────────────────────────────────────────────

# ── LG TV control ─────────────────────────────────────────────────────────────
_TV_IP       = "192.168.68.65"
_TV_MAC      = "64:CB:E9:BA:3F:DE"
_TV_KEY_PATH = _gil_data() / "lg_tv_key.json"


def _wake_on_lan(mac: str) -> None:
    import socket
    mac_bytes = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    magic     = b"\xff" * 6 + mac_bytes * 16
    targets   = ["<broadcast>", "192.168.68.255", _TV_IP]
    for port in (9, 7):
        for addr in targets:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.sendto(magic, (addr, port))
            except Exception:
                pass


async def _tv_exec(command: str) -> str:
    from aiowebostv import WebOsClient

    client_key = None
    if _TV_KEY_PATH.exists():
        with open(_TV_KEY_PATH) as f:
            client_key = json.load(f).get("client_key")

    client = WebOsClient(_TV_IP, client_key=client_key)
    await client.connect()

    if client.client_key and client.client_key != client_key:
        _TV_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_TV_KEY_PATH, "w") as f:
            json.dump({"client_key": client.client_key}, f)

    cmd = command.lower().strip()
    try:
        if cmd in ("on", "power on", "turn on", "wake"):
            await client.disconnect()
            _wake_on_lan(_TV_MAC)
            return "Waking the TV."

        if cmd in ("off", "power off", "turn off"):
            await client.power_off()
            return "TV is off."

        if cmd == "mute":
            await client.mute(True)
            return "TV muted."

        if cmd == "unmute":
            await client.mute(False)
            return "TV unmuted."

        if cmd == "volume up":
            await client.volume_up()
            return "Volume up."

        if cmd == "volume down":
            await client.volume_down()
            return "Volume down."

        if cmd.startswith("volume up ") or cmd.startswith("volume down "):
            parts = cmd.split()
            try:
                step      = int(parts[-1])
                direction = 1 if parts[1] == "up" else -1
                info      = await client.get_volume()
                current   = info.get("volume", 0) if isinstance(info, dict) else int(info)
                new_vol   = max(0, min(100, current + direction * step))
                await client.set_volume(new_vol)
                return f"Volume {'up' if direction > 0 else 'down'} to {new_vol}."
            except Exception as e:
                return f"Volume adjust failed: {e}"

        if cmd.startswith("volume "):
            try:
                vol = int(cmd.split()[-1])
                await client.set_volume(vol)
                return f"Volume set to {vol}."
            except ValueError:
                return "Couldn't parse volume level."

        if cmd.startswith("hdmi"):
            parts = cmd.split()
            num   = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            inputs = await client.get_inputs()
            match  = next(
                (i for i in inputs
                 if f"HDMI_{num}" in i.get("appId", "") or
                    f"HDMI {num}" in i.get("label", "")),
                None
            )
            if match:
                await client.set_input(match["inputId"])
                return f"Switched to HDMI {num}."
            return f"HDMI {num} not found."

        if "netflix" in cmd:
            await client.launch_app("netflix")
            return "Opening Netflix."

        if "youtube" in cmd:
            await client.launch_app("youtube.leanback.v4")
            return "Opening YouTube."

        return f"Unknown TV command: {command}"
    finally:
        await client.disconnect()


def tv_control(command: str) -> str:
    import asyncio
    try:
        return asyncio.run(_tv_exec(command))
    except Exception as e:
        return f"TV error: {e}"


def execute_action(action: str, target: str) -> str | None:
    handlers = {
        "open_app":        lambda: open_app(target),
        "open_url":        lambda: open_url(target),
        "system_vitals":   lambda: _handle_vitals(),
        "web_search":      lambda: open_web_search(target),
        "web_research":    lambda: web_research(target),
        "sign_in":         lambda: sign_in(target),
        "take_screenshot": lambda: _handle_screenshot(),
        "build":           lambda: build_project(*_split_target(target)),
        "open_terminal":   lambda: open_terminal(target),
        # Window management
        "focus_window":    lambda: focus_window(target),
        "arrange_windows": lambda: arrange_windows(*_split_target(target)),
        "close_window":    lambda: close_window(target),
        "minimize_all":    lambda: minimize_all(),
        "maximize_window": lambda: maximize_window(target),
        # File system
        "open_file":       lambda: open_file(target),
        "read_file":       lambda: read_file(target),
        "list_directory":  lambda: list_directory(target),
        "find_file":       lambda: find_file(target),
        # Clipboard
        "set_clipboard":   lambda: set_clipboard_text(target),
        "get_clipboard":   lambda: get_clipboard_text(),
        # LG TV
        "tv":              lambda: tv_control(target),
        # Modes
        "set_mode":        lambda: _mode_control(target),
        # PC power & volume
        "pc":              lambda: _pc_power(target),
        "pc_sleep":        lambda: _pc_power("sleep"),
        "pc_lock":         lambda: _pc_power("lock"),
        "pc_restart":      lambda: _pc_power("restart"),
        "pc_shutdown":     lambda: _pc_power("shutdown"),
        "pc_volume":       lambda: _pc_vol(target),
        # Weather
        "weather":         lambda: _weather(target),
        # Reminders
        "reminder":        lambda: _reminder(target),
        "list_reminders":  lambda: _list_reminders(),
        # Notes & clipboard history
        "note":            lambda: _save_note(target),
        "list_notes":      lambda: _list_notes(),
        "clip_history":    lambda: _clip_history(),
        # Spotify
        "spotify":         lambda: _spotify(target),
        # Morning briefing
        "briefing":        lambda: _briefing(target),
        # Location & nearby
        "nearby":          lambda: _nearby(target),
        "directions":      lambda: _directions(target),
        "my_location":     lambda: _my_location(),
        "food_delivery":   lambda: _food_delivery(target),
        # News
        "news":            lambda: _news(target),
        "open_article":    lambda: _open_article(target),
        # Calendar
        "calendar":        lambda: _calendar(target),
        "add_event":       lambda: _add_event(target),
        # Camera vision
        "look":            lambda: _look(target),
    }
    handler = handlers.get(action)
    if handler:
        # Publish to the live activity feed so the chat shows what GIL is doing.
        # Skipped inside missions — the mission runner publishes its own steps.
        try:
            import activity
            if activity.in_group():
                aid = None
            else:
                kind, label = activity.label_for(action, target)
                aid = activity.start(kind, label)
        except Exception:
            aid = None
        try:
            result = handler()
        except Exception as exc:
            if aid is not None:
                try:
                    import activity
                    activity.fail(aid, str(exc)[:120])
                except Exception:
                    pass
            raise
        if aid is not None:
            try:
                import activity
                detail = (result or "").strip()[:120] if isinstance(result, str) else ""
                activity.done(aid, detail)
            except Exception:
                pass
        return result
    print(f"[G.I.L. ACTIONS] Unknown action: {action}")
    return None


def _split_target(target: str) -> tuple[str, str]:
    parts = [p.strip() for p in target.split("|", 1)]
    return parts[0], (parts[1] if len(parts) > 1 else "")


# Characters that let one command chain into another under a shell / cmd.
# A real app name, path, or URL never needs these, so their presence in a
# launch target means someone tried to smuggle a second command through.
_SHELL_META = ("&", "|", ";", "`", "$(", ">", "<", "\n", "\r", "%")


def _has_shell_meta(s: str) -> bool:
    return any(m in s for m in _SHELL_META)


# ── App launcher ──────────────────────────────────────────────────────────────

_STORE_IDS: dict[str, str] = {}


def _launch_store_app(target: str) -> bool:
    """Start a Microsoft Store app (Spotify, WhatsApp…). They have no .lnk or .exe to run — the
    files in their WindowsApps package folder can't be started directly — so Windows launches
    them by app id, which Get-StartApps lists."""
    if IS_MAC:
        return False                                                    # there are no Store apps on a Mac
    name = re.sub(r"[^\w .+-]", "", str(target))[:40].strip()      # a plain app name: nothing PowerShell could act on
    if len(name) < 3:
        return False
    key = name.lower()
    appid = _STORE_IDS.get(key)
    if appid is None:
        ps = (f"(Get-StartApps | Where-Object {{ $_.Name -eq '{name}' -or $_.Name -like '{name}*' }} "
              f"| Select-Object -First 1).AppID")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                                 capture_output=True, text=True, timeout=12,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        except Exception as exc:
            print(f"[G.I.L. ACTIONS] Get-StartApps failed: {exc}")
            return False
        appid = out.splitlines()[0].strip() if out else ""
        if not re.fullmatch(r"[\w.\-!{}\\ ()]+", appid):              # an app id, nothing else
            return False
        _STORE_IDS[key] = appid
    try:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + appid], creationflags=subprocess.CREATE_NO_WINDOW)
        print(f"[G.I.L. ACTIONS] Opened Store app: {appid}")
        return True
    except OSError as exc:
        print(f"[G.I.L. ACTIONS] Store app launch failed: {exc}")
        return False


def _open_app_mac(target: str, path: str | None) -> str:
    """open_app on a Mac: the app the index found, else a web version, else `open -a <name>`."""
    desk = _desk()
    if path and desk.open_app_path(path):
        print(f"[G.I.L. ACTIONS] Opened: {path}")
        return f"Launched {target}."
    key = target.lower().strip()
    if key in WEB_FALLBACKS:
        webbrowser.open(WEB_FALLBACKS[key])
        return f"Opened {target} in browser."
    if _has_shell_meta(target) or target.strip().startswith("-"):
        print(f"[G.I.L. ACTIONS] Refused launch with shell metacharacters: {target}")
        return f"Could not find {target}."
    from mac import links
    ok, _ = links.open_app(target)
    if ok:
        return f"Attempted to launch {target}."
    _stubborn_speak(f"The system is being stubborn with {target}. I'll keep trying.")
    return f"Could not find {target}."


def open_app(target: str) -> str:
    path = _find_app(target)

    if IS_MAC:
        return _open_app_mac(target, path)

    if path and "\\windowsapps\\" in path.lower():
        # A Store app's package folder (all the app index finds for Spotify is its spotify_cli.exe).
        # startfile "succeeds" on it and nothing opens — launch it the way Windows does instead.
        if _launch_store_app(target):
            return f"Launched {target}."
        path = None

    if path:
        try:
            os.startfile(path)
            print(f"[G.I.L. ACTIONS] Opened: {path}")
            return f"Launched {target}."
        except Exception as exc:
            print(f"[G.I.L. ACTIONS] startfile failed: {exc}")
            try:
                subprocess.Popen(path, shell=True, creationflags=subprocess.CREATE_NO_WINDOW)
                return f"Launched {target}."
            except Exception as exc2:
                print(f"[G.I.L. ACTIONS] Shell launch failed: {exc2}")

    key = target.lower().strip()
    if key in WEB_FALLBACKS:
        webbrowser.open(WEB_FALLBACKS[key])
        return f"Opened {target} in browser."

    if _has_shell_meta(target):
        print(f"[G.I.L. ACTIONS] Refused launch with shell metacharacters: {target}")
        return f"Could not find {target}."

    try:
        subprocess.Popen(target, shell=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return f"Attempted to launch {target}."
    except Exception as exc:
        print(f"[G.I.L. ACTIONS] All launch methods failed: {exc}")
        _stubborn_speak(f"The system is being stubborn with {target}. I'll keep trying.")
        return f"Could not find {target}."


# ── URL opener ────────────────────────────────────────────────────────────────

def open_url(target: str) -> str:
    """Open a URL. Tries webbrowser first, then os.startfile, then shell as fallback."""
    if IS_MAC:
        if _desk().open_url(target) or webbrowser.open(target):
            return f"Opened {target}"
        _stubborn_speak("Browser failed to launch. Trying an alternative method now.")
        return f"Failed to open {target}"
    try:
        result = webbrowser.open(target)
        if result:
            print(f"[G.I.L. ACTIONS] Opened URL: {target}")
            return f"Opened {target}"
        raise RuntimeError("webbrowser.open returned False")
    except Exception as exc:
        print(f"[G.I.L. ACTIONS] webbrowser failed ({exc}), trying shell...")
    try:
        os.startfile(target)
        return f"Opened {target}"
    except Exception as exc2:
        print(f"[G.I.L. ACTIONS] os.startfile failed ({exc2}), trying subprocess...")
    try:
        # `&`/`%` are legal in URLs (query strings, encoding) so we can't use the
        # app-name guard here — but these characters never appear in a valid URL
        # and would let `cmd /c start` chain a second command, so refuse them.
        if any(c in target for c in ("|", "<", ">", "`", "^", "\n", "\r")):
            print(f"[G.I.L. ACTIONS] Refused URL with unsafe characters: {target}")
            return f"Failed to open {target}"
        subprocess.Popen(["cmd", "/c", "start", "", target], creationflags=subprocess.CREATE_NO_WINDOW)
        return f"Opened {target}"
    except Exception as exc3:
        print(f"[G.I.L. ACTIONS] All URL open methods failed: {exc3}")
        _stubborn_speak(f"Browser failed to launch. Trying an alternative method now.")
        return f"Failed to open {target}"


# ── Sign-in ───────────────────────────────────────────────────────────────────

def sign_in(service: str) -> str:
    from credentials import get_credential
    if not IS_MAC:
        import pyautogui

    cred = get_credential(service)
    if not cred:
        _stubborn_speak(f"I don't have credentials stored for {service}. Add them via settings or just tell me.")
        return f"No credentials stored for {service}."

    username, password = cred
    key = service.lower().strip()

    url = SIGNIN_URLS.get(key)
    if url:
        webbrowser.open(url)
    else:
        app_path = _find_app(service)
        if app_path and IS_MAC:
            _desk().open_app_path(app_path)
        elif app_path:
            os.startfile(app_path)
        else:
            webbrowser.open(
                f"https://www.google.com/search?q={urllib.parse.quote(service + ' login')}"
            )

    print(f"[G.I.L. ACTIONS] Waiting for {service} to load...")
    time.sleep(3.5)

    if IS_MAC:
        desk = _desk()
        try:
            for text, last in ((username, False), (password, True)):
                desk.clipboard_set(text)
                ok, why = desk.hotkey("cmd", "a")
                if not ok:
                    return why
                desk.hotkey("cmd", "v")
                time.sleep(0.15)
                desk.hotkey("return" if last else "tab")
                time.sleep(0.3)
        finally:
            _clear_clipboard()
        return f"Signed in to {service}."

    try:
        _set_clipboard(username)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.15)
        pyautogui.press("tab")
        time.sleep(0.3)
        _set_clipboard(password)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.15)
        pyautogui.press("enter")
    finally:
        _clear_clipboard()

    return f"Signed in to {service}."


# ── System vitals ─────────────────────────────────────────────────────────────

def get_vitals() -> dict:
    cpu     = psutil.cpu_percent(interval=None)
    mem     = psutil.virtual_memory()
    disk    = psutil.disk_usage("/")
    battery = psutil.sensors_battery()
    return {
        "cpu_percent":     cpu,
        "ram_used_gb":     round(mem.used  / (1024 ** 3), 1),
        "ram_total_gb":    round(mem.total / (1024 ** 3), 1),
        "ram_percent":     mem.percent,
        "disk_used_gb":    round(disk.used  / (1024 ** 3), 1),
        "disk_total_gb":   round(disk.total / (1024 ** 3), 1),
        "disk_percent":    disk.percent,
        "battery_percent": battery.percent      if battery else "N/A",
        "charging":        battery.power_plugged if battery else "N/A",
        "timestamp":       datetime.now().strftime("%H:%M:%S"),
    }


def _handle_vitals() -> str:
    v = get_vitals()
    report = (
        f"\n{'=' * 42}\n"
        f"  G.I.L. SYSTEM DIAGNOSTIC — {v['timestamp']}\n"
        f"{'=' * 42}\n"
        f"  CPU        : {v['cpu_percent']}%\n"
        f"  RAM        : {v['ram_used_gb']} / {v['ram_total_gb']} GB  ({v['ram_percent']}%)\n"
        f"  Disk       : {v['disk_used_gb']} / {v['disk_total_gb']} GB  ({v['disk_percent']}%)\n"
        f"  Battery    : {v['battery_percent']}%  |  Charging: {v['charging']}\n"
        f"{'=' * 42}\n"
    )
    print(report)
    return report


# ── Screenshot ────────────────────────────────────────────────────────────────

def _handle_screenshot() -> str:
    if IS_MAC:
        from mac import system as _sys
        folder = _sys.pictures_dir()
        ok, msg = _sys.screenshot(folder)
        if not ok:
            print(f"[G.I.L. ACTIONS] Screenshot failed: {msg}")
            return ""
        newest = sorted(folder.glob("GIL_*.png"), key=lambda f: f.stat().st_mtime)
        return newest[-1].name if newest else msg
    try:
        import pyautogui
        pics = os.path.join(os.path.expanduser("~"), "Pictures")
        os.makedirs(pics, exist_ok=True)
        filename = f"GIL_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        path     = os.path.join(pics, filename)
        img      = pyautogui.screenshot()
        img.save(path)
        print(f"[G.I.L. ACTIONS] Screenshot saved: {path}")
        return filename
    except Exception as exc:
        print(f"[G.I.L. ACTIONS] Screenshot failed: {exc}")
        return ""


# ── Project builder ──────────────────────────────────────────────────────────

def build_project(description: str, project_name: str = "") -> bool:
    """Create a Desktop folder and build the project.
    Website/web requests are handled by webgen (no CMD ever opens for those).
    Code/app projects spawn claude -p in a terminal."""
    import re
    from pathlib import Path

    desktop = Path.home() / "Desktop"

    if not project_name:
        words = re.sub(r"[^a-z0-9 ]", "", description.lower()).split()
        skip  = {"a","the","an","me","build","create","make","for","with","and",
                 "to","of","i","want","need","new","app","web","page","site","that"}
        meaningful = [w for w in words if w not in skip][:5]
        project_name = "-".join(meaningful) or "gil-project"

    project_dir = desktop / project_name
    project_dir.mkdir(parents=True, exist_ok=True)

    task_file = project_dir / "TASK.md"
    if not task_file.exists():
        task_file.write_text(
            f"# Task\n\n{description}\n\n"
            "Build this completely. If it's a web app make it visually polished and fully functional.\n"
        )

    # ── Website guard: if this looks like a website/page request, never open CMD.
    # Use webgen directly so the browser opens silently with the finished site.
    _WEB_WORDS = {
        "website", "web site", "webpage", "web page", "landing page", "landing",
        "web app", "web application", "html", "frontend", "front-end", "site",
        "homepage", "home page", "front end",
    }
    _desc_check = (description + " " + project_name).lower()
    if any(w in _desc_check for w in _WEB_WORDS):
        print(f"[G.I.L. BUILD] Website detected in '{project_name}' — redirecting to webgen (no CMD).")
        try:
            from webgen import generate_for_project
            result = generate_for_project(project_dir)
            print(f"[G.I.L. BUILD] Webgen complete: {result}")
        except Exception as exc:
            print(f"[G.I.L. BUILD] Webgen failed: {exc}")
        return True

    dir_str  = str(project_dir)
    if IS_MAC:
        ok = _desk().open_terminal("cat TASK.md | claude -p --dangerously-skip-permissions", cwd=dir_str)
        print(f"[G.I.L. BUILD] {'Spawned' if ok else 'Could not spawn'} terminal for '{project_name}'.")
        return ok
    cmd_body = f'cd /d "{dir_str}" && type TASK.md | claude -p --dangerously-skip-permissions'

    for launcher in [
        ["wt", "-d", dir_str, "cmd", "/k", cmd_body],
        ["cmd", "/c", "start", "cmd", "/k", cmd_body],
    ]:
        try:
            subprocess.Popen(launcher)
            print(f"[G.I.L. BUILD] Spawned terminal for '{project_name}'.")
            return True
        except FileNotFoundError:
            continue
        except Exception as exc:
            print(f"[G.I.L. BUILD] Launch failed: {exc}")
            break

    return False


def open_terminal(command: str = "") -> bool:
    """Open a new terminal window, optionally running a command."""
    if IS_MAC:
        return _desk().open_terminal(command)
    for launcher in (
        ["wt", "cmd", "/k", command] if command else ["wt"],
        ["cmd", "/c", "start", "cmd", "/k", command] if command else ["cmd", "/c", "start", "cmd"],
    ):
        try:
            subprocess.Popen(launcher)
            return True
        except FileNotFoundError:
            continue
        except Exception as exc:
            print(f"[G.I.L. ACTIONS] open_terminal failed: {exc}")
            break
    return False


# ── Web search ────────────────────────────────────────────────────────────────

def get_spotify_now_playing() -> str | None:
    """Read the currently playing track from Spotify's window title."""
    if IS_MAC:
        return _desk().now_playing()
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "$p = Get-Process | Where-Object { $_.Name -like '*spotify*' -and $_.MainWindowTitle -ne '' };"
             "if ($p) { $p[0].MainWindowTitle }"],
            capture_output=True, text=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        title = result.stdout.strip()
        print(f"[G.I.L. SPOTIFY] Window title: '{title}'")
        if title and title.lower() not in ("spotify", "spotify premium", ""):
            return title
    except Exception as exc:
        print(f"[G.I.L. SPOTIFY] {exc}")
    return None


def open_web_search(query: str) -> str:
    # Route video requests to YouTube directly
    lower = query.lower()
    if any(w in lower for w in ("video", "youtube", "watch", "tutorial", "explained", "lecture")):
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}"
    else:
        url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
    webbrowser.open(url)
    return f"Search opened: {query}"


def web_research(query: str) -> str:
    """
    Fetch real web results for query and return a spoken summary via Groq.
    Uses DuckDuckGo Instant Answer API first, falls back to scraping top result snippets.
    """
    import requests as _rq

    snippets: list[str] = []

    # 1. DuckDuckGo Instant Answer API (no key, fast)
    try:
        r = _rq.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_redirect": 1, "no_html": 1},
            timeout=6,
            headers={"User-Agent": "GIL/1.0"},
        )
        data = r.json()
        if data.get("AbstractText"):
            snippets.append(data["AbstractText"][:600])
        for result in data.get("RelatedTopics", [])[:4]:
            if isinstance(result, dict) and result.get("Text"):
                snippets.append(result["Text"][:200])
    except Exception:
        pass

    # 2. Fallback: DuckDuckGo HTML search — parse result snippets
    if not snippets:
        try:
            r = _rq.get(
                f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}",
                timeout=8,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            )
            import re as _re
            # Extract result snippets from the HTML
            texts = _re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', r.text, _re.DOTALL)
            for t in texts[:5]:
                clean = _re.sub(r"<[^>]+>", "", t).strip()
                if clean:
                    snippets.append(clean[:300])
        except Exception:
            pass

    if not snippets:
        return f"I couldn't fetch live results for '{query}'. Try opening a browser search instead."

    # Summarize with Groq
    combined = "\n".join(f"- {s}" for s in snippets[:6])
    groq_key = os.getenv("GROQ_API_KEY", "") or os.getenv("GROQ_API_KEY_2", "")
    if not groq_key:
        # No LLM — return raw first snippet
        return snippets[0][:280]

    try:
        resp = _rq.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
            json={
                "model": "qwen/qwen3.8-27b",
                "messages": [
                    {"role": "system", "content": "Summarize the key finding in 2 short spoken sentences. No markdown, no bullets. Conversational."},
                    {"role": "user", "content": f"Query: {query}\n\nWeb results:\n{combined}"},
                ],
                "temperature": 0.2,
                "max_tokens": 120,
            },
            timeout=10,
        )
        return resp.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        return snippets[0][:280]


# ── Song identification (Shazam) ──────────────────────────────────────────────

def identify_song(on_result: callable) -> None:
    """
    Record ~10 seconds of audio from the mic, identify the song via Shazam,
    and call on_result(text) with the result. Runs synchronously — call from a thread.
    """
    import wave, tempfile, asyncio
    import numpy as np
    import sounddevice as sd

    SAMPLERATE = 44100
    DURATION   = 15

    try:
        # Pick the microphone explicitly
        mic_index = None
        devices   = sd.query_devices()
        for i, dev in enumerate(devices):
            if dev["max_input_channels"] > 0 and "microphone" in dev["name"].lower():
                mic_index = i
                print(f"[G.I.L. SONG ID] Using mic: {dev['name']}")
                break
        if mic_index is None:
            mic_index = sd.default.device[0]
            print(f"[G.I.L. SONG ID] Using default input: {devices[mic_index]['name']}")

        audio = sd.rec(int(DURATION * SAMPLERATE), samplerate=SAMPLERATE,
                       channels=1, dtype="float32", device=mic_index)
        sd.wait()

        # Normalize — boost quiet recordings to full volume
        samples = audio.flatten()
        peak    = np.max(np.abs(samples))
        if peak > 0.001:
            samples = samples / peak * 0.95
        pcm = (samples * 32767).astype("int16")

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            wav_path = f.name
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLERATE)
            wf.writeframes(pcm.tobytes())

        import requests
        print(f"[G.I.L. SONG ID] Sending {DURATION}s of audio to audd.io...")
        with open(wav_path, "rb") as f:
            resp = requests.post(
                "https://api.audd.io/",
                files={"file": ("audio.wav", f, "audio/wav")},
                data={"api_token": os.getenv("AUDD_API_KEY", "test"), "return": "apple_music,spotify"},
                timeout=20,
            )
        os.unlink(wav_path)

        print(f"[G.I.L. SONG ID] audd.io response: {resp.text[:200]}")
        data  = resp.json()
        track = data.get("result") or {}
        title  = track.get("title", "")
        artist = track.get("artist", "")

        if title:
            on_result(f"That's {title} by {artist}." if artist else f"That's {title}.")
        else:
            on_result("Couldn't identify that one — hold the phone closer and try again.")

    except Exception as exc:
        print(f"[G.I.L. SONG ID] Error: {exc}")
        on_result("Song identification failed. Make sure the audio is playing clearly.")


# ── Window management ─────────────────────────────────────────────────────────

def focus_window(app_name: str) -> str:
    """Bring a named app window to the foreground."""
    if IS_MAC:
        return _desk().focus_app(app_name)[1]
    import ctypes
    user32 = ctypes.windll.user32
    found  = [None]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def enum_cb(hwnd, lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if app_name.lower() in buf.value.lower():
                found[0] = hwnd
                return False
        return True

    user32.EnumWindows(enum_cb, 0)
    if found[0]:
        user32.ShowWindow(found[0], 9)    # SW_RESTORE
        user32.SetForegroundWindow(found[0])
        return f"Focused: {app_name}"
    return f"Window not found: {app_name}"


def arrange_windows(app1: str, app2: str = "") -> str:
    """Tile two apps side by side using Win+Left / Win+Right."""
    if IS_MAC:
        return _desk().arrange_windows(app1, app2)[1]
    import pyautogui
    if app1:
        focus_window(app1)
        time.sleep(0.4)
        pyautogui.hotkey("win", "left")
        time.sleep(0.3)
    if app2:
        focus_window(app2)
        time.sleep(0.4)
        pyautogui.hotkey("win", "right")
    return f"Arranged windows: {app1} | {app2 or 'other'}"


def close_window(app_name: str) -> str:
    """Close a named app window gracefully."""
    if IS_MAC:
        return _desk().quit_app(app_name)[1]
    for proc in psutil.process_iter(["name", "pid"]):
        if app_name.lower() in (proc.info.get("name") or "").lower():
            try:
                proc.terminate()
                return f"Closed: {app_name}"
            except Exception as exc:
                return f"Could not close {app_name}: {exc}"
    return f"Process not found: {app_name}"


def minimize_all() -> str:
    """Show desktop (Win+D)."""
    if IS_MAC:
        from mac import system as _sys
        return _sys.show_desktop()[1]
    import pyautogui
    pyautogui.hotkey("win", "d")
    return "Showing desktop."


def maximize_window(app_name: str) -> str:
    """Maximize a named app window."""
    if IS_MAC:
        return _desk().maximize_window(app_name)[1]
    import ctypes
    user32 = ctypes.windll.user32

    if not app_name:
        hwnd = user32.GetForegroundWindow()
    else:
        focus_window(app_name)
        time.sleep(0.2)
        hwnd = user32.GetForegroundWindow()

    user32.ShowWindow(hwnd, 3)   # SW_MAXIMIZE
    return f"Maximized: {app_name or 'active window'}"


# ── File system ───────────────────────────────────────────────────────────────

def open_file(path: str) -> str:
    """Open a file with its default application."""
    import os
    expanded = os.path.expandvars(os.path.expanduser(path))
    if not os.path.exists(expanded):
        # try home / desktop search
        from pathlib import Path
        candidates = list(Path.home().glob(f"**/{path}"))
        if candidates:
            expanded = str(candidates[0])
        else:
            return f"File not found: {path}"
    try:
        if IS_MAC:
            if not _desk().open_path(expanded):
                return f"Could not open {path}"
            return f"Opened: {expanded}"
        os.startfile(expanded)
        return f"Opened: {expanded}"
    except Exception as exc:
        return f"Could not open {path}: {exc}"


def read_file(path: str) -> str:
    """Read a text file and return its content (capped at 3000 chars)."""
    import os
    expanded = os.path.expandvars(os.path.expanduser(path))
    if not os.path.exists(expanded):
        return f"File not found: {path}"
    try:
        with open(expanded, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(3000)
        lines = len(content.splitlines())
        return f"[{path}  —  {lines} lines]\n{content}"
    except Exception as exc:
        return f"Could not read {path}: {exc}"


def list_directory(path: str = "") -> str:
    """List directory contents."""
    from pathlib import Path
    import os
    target = Path(os.path.expandvars(os.path.expanduser(path or "~")))
    if not target.exists():
        return f"Directory not found: {path}"
    try:
        entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
        lines   = []
        for e in entries[:40]:
            icon = "📁" if e.is_dir() else "📄"
            lines.append(f"{icon} {e.name}")
        return f"{target}\n" + "\n".join(lines)
    except Exception as exc:
        return f"Could not list {path}: {exc}"


def find_file(name: str) -> str:
    """Search for a file by name pattern in user's home directory."""
    from pathlib import Path
    home = Path.home()
    try:
        import activity
    except Exception:
        activity = None
    # Search common locations, publishing each folder scanned as its own live
    # activity step — so the chat shows exactly where GIL is looking, like Claude.
    search_dirs = [
        home / "Documents", home / "Desktop", home / "Downloads",
        home / "project_gil", home / "Pictures", home,
    ]
    # Fuzzy scoring: "retrac" finds retract.pdf, re-trac_v2.docx, Retrace…
    # exact > prefix > substring > close-spelling (difflib) > subsequence.
    from difflib import SequenceMatcher

    query = name.strip().lower()
    query_stem = query.rsplit(".", 1)[0]
    q_clean = "".join(c for c in query_stem if c.isalnum())

    def _score(fname: str) -> float:
        stem = fname.rsplit(".", 1)[0].lower()
        clean = "".join(c for c in stem if c.isalnum())
        if stem == query_stem or fname.lower() == query:
            return 1.0
        if stem.startswith(query_stem) or clean.startswith(q_clean):
            return 0.92
        if query_stem in stem or q_clean in clean:
            return 0.85
        ratio = SequenceMatcher(None, q_clean, clean).ratio()
        if ratio >= 0.72:
            return ratio * 0.9
        it = iter(clean)   # subsequence: "rtc" hidden inside "retract"
        if len(q_clean) >= 4 and all(ch in it for ch in q_clean):
            return 0.55
        return 0.0

    SKIP = {"__pycache__", ".git", "node_modules", "appdata", "dist",
            "venv", ".venv", "_internal"}
    seen_dirs, scored = set(), {}
    for d in search_dirs:
        if not d.is_dir() or d in seen_dirs:
            continue
        seen_dirs.add(d)
        aid = activity.start("search", f"Searching {d}") if activity else None
        found_here, scanned = 0, 0
        try:
            import os as _os
            for root, dirs, files in _os.walk(str(d)):
                dirs[:] = [x for x in dirs if x.lower() not in SKIP
                           and not x.startswith(".")]
                if root[len(str(d)):].count(_os.sep) >= 4:
                    dirs[:] = []
                for f in files:
                    scanned += 1
                    if scanned > 20000:
                        break
                    s = _score(f)
                    if s > 0:
                        p = _os.path.join(root, f)
                        if p not in scored or scored[p] < s:
                            scored[p] = s
                            found_here += 1
                if scanned > 20000:
                    break
        except Exception:
            pass
        if activity and aid is not None:
            activity.done(aid, f"{found_here} match(es)" if found_here
                          else "nothing here")

    if scored:
        best = sorted(scored.items(), key=lambda kv: -kv[1])[:8]
        return "\n".join(p if s >= 0.99 else f"{p}   (close match)"
                         for p, s in best)
    return (f"No files similar to '{name}' found in the usual locations — "
            "I checked spelling variations too.")


# ── New feature wrappers ─────────────────────────────────────────────────────

def _mode_control(mode_name: str) -> str:
    try:
        from modes import set_mode
        return set_mode(mode_name)
    except Exception:
        return "Couldn't switch modes right now."


def _pc_power(command: str) -> str:
    try:
        from pc_control import pc_power_control
        return pc_power_control(command)
    except Exception:
        return "PC power control failed."


def _pc_vol(command: str) -> str:
    try:
        from pc_control import pc_volume_control
        return pc_volume_control(command)
    except Exception:
        return "Couldn't adjust the volume."


def _weather(location: str = "") -> str:
    try:
        from weather import get_weather
        return get_weather(location)
    except Exception:
        return "Couldn't fetch weather right now."


def _reminder(text: str) -> str:
    try:
        from reminders import add_reminder
        return add_reminder(text)
    except Exception:
        return "Couldn't set the reminder."


def _list_reminders() -> str:
    try:
        from reminders import list_reminders
        return list_reminders()
    except Exception:
        return "Couldn't retrieve reminders."


def _save_note(text: str) -> str:
    try:
        from notes import save_note
        return save_note(text)
    except Exception:
        return "Couldn't save the note."


def _list_notes() -> str:
    try:
        from notes import list_notes
        return list_notes()
    except Exception:
        return "Couldn't retrieve notes."


def _clip_history() -> str:
    try:
        from notes import get_clip_history
        return get_clip_history()
    except Exception:
        return "Couldn't read clipboard history."


def _spotify(command: str) -> str:
    try:
        from spotify_control import spotify_control
        return spotify_control(command)
    except Exception:
        return "Spotify isn't responding right now."


def _briefing(location: str = "") -> str:
    try:
        from briefing import build_briefing
        return build_briefing(location)
    except Exception as exc:
        return f"Briefing error: {exc}"


def _nearby(query: str) -> str:
    try:
        from location import open_nearby
        return open_nearby(query or "things to do")
    except Exception as exc:
        return f"Map error: {exc}"


def _directions(destination: str) -> str:
    try:
        from location import open_directions
        mode = "walking" if any(w in destination.lower() for w in ("walk", "walking", "on foot")) else "driving"
        dest = destination.lower().replace("walking", "").replace("walk", "").replace("driving", "").strip()
        return open_directions(dest or destination, mode=mode)
    except Exception as exc:
        return f"Directions error: {exc}"


def _my_location() -> str:
    try:
        from location import get_location_string
        loc = get_location_string()
        return f"You're in {loc}."
    except Exception as exc:
        return f"Location error: {exc}"


def _food_delivery(query: str = "") -> str:
    try:
        from location import open_food_delivery
        return open_food_delivery(query)
    except Exception as exc:
        return f"Food delivery error: {exc}"


def _news(category: str = "") -> str:
    try:
        from news import get_news, build_news_speech
        articles = get_news(force=True)
        return build_news_speech(articles, count=3)
    except Exception as exc:
        return f"News error: {exc}"


def _open_article(index_str: str = "0") -> str:
    try:
        from news import open_news_article
        idx = int(index_str) if index_str.isdigit() else 0
        return open_news_article(idx)
    except Exception as exc:
        return f"Article error: {exc}"


def _calendar(period: str = "today") -> str:
    try:
        from gcalendar import get_todays_events, get_upcoming_events
        from gcalendar import build_today_speech, build_upcoming_speech
        period = period.lower().strip()
        if period in ("week", "upcoming", "next week", "this week"):
            return build_upcoming_speech(get_upcoming_events(7))
        if period in ("tomorrow",):
            return build_upcoming_speech(get_upcoming_events(2))
        return build_today_speech(get_todays_events())
    except Exception as exc:
        return f"Calendar error: {exc}"


def _add_event(target: str) -> str:
    try:
        from gcalendar import parse_event_target, add_event
        title, start_iso, duration = parse_event_target(target)
        return add_event(title, start_iso, duration)
    except Exception as exc:
        return f"Add event error: {exc}"


#: How recently an attachment counts as "the thing we are talking about".
#: Long enough to cover reading a reply and typing a follow-up, short enough
#: that yesterday's screenshot never hijacks a genuine camera request.
RECENT_IMAGE_SECS = 180.0
_recent_image: tuple = ()          # (path, unix time)


def note_attached_image(path: str) -> None:
    """Remember an image the user just attached, so `look` uses it."""
    global _recent_image
    _recent_image = (str(path), time.time())


def _recent_attachment():
    if not _recent_image:
        return None
    path, when = _recent_image
    if time.time() - when > RECENT_IMAGE_SECS:
        return None
    return path if os.path.exists(path) else None


def _look(question: str = "") -> str:
    """Look at whatever the user actually means.

    "What do you see" maps to this, and it used to mean the WEBCAM,
    unconditionally — so attaching a photo and asking about it switched the
    camera on and described the user instead of their picture. If something was
    attached moments ago that is plainly the subject; the camera is what you
    look through when there is nothing else to look at.
    """
    recent = _recent_attachment()
    if recent:
        try:
            import base64
            import io as _io

            import vision_model
            from PIL import Image
            img = vision_model.fit_for_send(Image.open(recent), detail="scene")
            buf = _io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=82)
            b64 = base64.b64encode(buf.getvalue()).decode()
            q = question.strip() or ("Describe this image. If it shows an "
                                     "error, code, a document or handwriting, "
                                     "quote the important text exactly.")
            ok, reading, err = vision_model.chat(
                vision_model.image_message(q, b64), max_tokens=1400,
                timeout=45, source_image=recent)
            if ok:
                return reading
        except Exception:
            pass
        # fall through to the camera rather than failing outright
    try:
        from eyes import look
        return look(question=question)
    except Exception as exc:
        return f"Camera error: {exc}"


# ── Clipboard public API ──────────────────────────────────────────────────────

def set_clipboard_text(text: str) -> str:
    """Put text on the clipboard."""
    try:
        _set_clipboard(text)
        return f"Clipboard set ({len(text)} chars)."
    except Exception as exc:
        return f"Clipboard set failed: {exc}"


def get_clipboard_text() -> str:
    """Read and return current clipboard content."""
    try:
        from context_engine import _read_clipboard
        return _read_clipboard() or "(clipboard empty)"
    except Exception:
        return "(could not read clipboard)"
