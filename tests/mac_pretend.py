"""
Makes a Python process behave like one on a Mac as far as the Windows-only parts go: sys.platform says "darwin", ctypes has no
windll/WinDLL, and winreg / msvcrt / winsound / tkinter / win32… cannot be imported. Used by the scripts the tests run in a
separate process (tests/mac_import_sim.py, tests/mac_engine_sim.py) — never imported by the tests themselves, because it
changes sys.platform for the whole process.

Call pretend() once, first thing. The standard library and the common packages are loaded BEFORE the change (they pick their
implementation by platform when they are first imported, and the real one is the one that works on this computer).
"""
import importlib
import sys

PRELOAD = ("subprocess", "multiprocessing", "asyncio", "tempfile", "shutil", "socket", "ssl", "logging", "threading",
           "http.server", "urllib.request", "sqlite3", "json", "pathlib", "ctypes", "ctypes.wintypes", "webbrowser",
           "concurrent.futures", "email", "zipfile", "uuid", "queue", "datetime", "hashlib", "base64", "platform",
           "numpy", "PIL", "PIL.Image", "requests", "psutil", "cv2", "sounddevice", "speech_recognition", "bcrypt",
           "edge_tts", "keyring", "unittest", "unittest.mock")

BLOCKED = {"winreg", "msvcrt", "winsound", "_winreg", "win32api", "win32con", "win32gui", "win32process", "pythoncom",
           "pywintypes", "win32com", "comtypes", "pycaw", "wmi", "pystray", "keyboard", "pygetwindow", "tkinter",
           "customtkinter", "pyautogui"}

WINDOWS_ONLY_MODULES = {"gui", "main", "camera_viewer", "watcher", "build", "viewer3d", "dev_setup_wizard", "gesture_badge",
                        "vigil_open", "tray_manager", "setup_wizard", "release", "seed_memory", "gil_icons"}


class _Blocker:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"No module named {name!r} (not on a Mac)")
        return None


def pretend() -> None:
    for name in PRELOAD:
        try:
            importlib.import_module(name)
        except Exception:                                    # a package this computer lacks: nothing to preload
            pass
    import ctypes
    for n in ("windll", "oledll", "WinDLL", "OleDLL", "WINFUNCTYPE", "WinError", "FormatError", "GetLastError",
              "get_last_error", "set_last_error", "HRESULT"):
        if hasattr(ctypes, n):
            delattr(ctypes, n)
    sys.platform = "darwin"
    sys.meta_path.insert(0, _Blocker())
    for k in list(sys.modules):
        if k.split(".")[0] in BLOCKED:
            del sys.modules[k]
