# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for GIL.app (named gil-app.spec, not GIL.spec: the repository already ignores gil.spec, the Windows build's) (the Mac app). Build with:  bash mac/build-app.sh
# (that script also fetches the hand model, makes the icon, signs the app and zips it).
#
# It is run on a Mac, once per chip: the Apple-Silicon build on an arm64 Mac, the Intel build on an
# x86_64 Mac (see .github/workflows/mac.yml). Nothing personal is bundled: only the code, the chat
# pages, two icons and the hand model.

import os
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

SPEC_DIR = Path(SPECPATH)                       # PyInstaller sets SPECPATH to the folder this file is in
ROOT = SPEC_DIR.parent
VERSION = re.search(r'VERSION\s*=\s*"([^"]+)"', (SPEC_DIR / "__init__.py").read_text(encoding="utf-8")).group(1)

datas, binaries, hiddenimports = [], [], []


def take(package):
    """Everything PyInstaller can find for a package (code, data files, compiled parts). A missing one is reported, not fatal:
    the app's own self-check then names it."""
    try:
        d, b, h = collect_all(package)
        datas.extend(d)
        binaries.extend(b)
        hiddenimports.extend(h)
    except Exception as exc:                    # noqa: BLE001
        print(f"[GIL.spec] could not collect {package}: {exc}")


# the camera and the hand model
for pkg in ("mediapipe", "cv2", "matplotlib", "PIL"):
    take(pkg)
# the Mac itself (pyobjc is a family of packages that import each other by name at run time)
for pkg in ("objc", "Foundation", "AppKit", "Quartz", "AVFoundation", "ApplicationServices", "CoreFoundation", "rumps"):
    take(pkg)
# knowing the person's face, hearing and speaking, Google and Spotify (each has data files or compiled parts of its own:
# onnxruntime its native library, sounddevice the PortAudio library, speech_recognition its recogniser data, certifi/httplib2
# the certificates, googleapiclient its API descriptions, keyring its list of back-ends)
for pkg in ("onnxruntime", "sounddevice", "_sounddevice_data", "speech_recognition", "edge_tts", "certifi", "httplib2",
            "googleapiclient", "google_auth_oauthlib", "google_auth_httplib2", "google.auth", "google.oauth2",
            "spotipy", "keyring", "bcrypt", "elevenlabs", "anthropic"):
    take(pkg)

for dist in ("mediapipe", "opencv-python-headless", "numpy", "Pillow", "rumps", "pyobjc-core",
             "pyobjc-framework-Quartz", "pyobjc-framework-AVFoundation", "protobuf", "requests", "keyring",
             "onnxruntime", "sounddevice", "SpeechRecognition", "edge-tts", "bcrypt", "psutil", "spotipy",
             "google-api-python-client", "google-auth", "google-auth-oauthlib", "google-auth-httplib2",
             "elevenlabs", "anthropic"):
    try:
        datas.extend(copy_metadata(dist))       # so the self-check can read each library's version
    except Exception:                           # noqa: BLE001
        pass

hiddenimports += collect_submodules("mac")
# The shared G.I.L. modules. PyInstaller finds most by following imports, but G.I.L. also loads some by name while it runs
# (the assistant's actions, the setup checks…), so every shared module is listed: a missing one would only show up when a
# person asks for that one feature. The Windows-only ones (the Tk windows, the floating-windows workspace, the Windows
# tray and watcher, the Windows build script) are left out.
_WINDOWS_ONLY = {"gui", "main", "camera_viewer", "watcher", "build", "viewer3d", "dev_setup_wizard", "gesture_badge",
                 "vigil_open", "tray_manager", "setup_wizard", "release", "seed_memory", "gil"}
hiddenimports += sorted(p.stem for p in ROOT.glob("*.py")
                        if not p.stem.startswith("_") and not p.stem.startswith("spatial_") and p.stem not in _WINDOWS_ONLY)
hiddenimports += [
    # the ones the gesture camera cannot start without, named outright so that renaming one fails the tests
    "gilplat", "logger", "gesture_platform", "gesture_classify", "gesture_catalog", "gesture_scan",
    "gesture_links", "gesture_service", "gesture_hub", "gestures",
]

# what the pages and the app show (read-only inside the app; everything the app writes goes to ~/Library)
datas.append((str(ROOT / "web_chat"), "web_chat"))
if (ROOT / "study_app").is_dir():                # the study-course template
    datas.append((str(ROOT / "study_app"), "study_app"))
for name in ("gil_icon_hq.png", "gil_logo.png", "hand_landmarker.task"):
    f = ROOT / "data" / name
    if f.is_file():
        datas.append((str(f), "data"))
    else:
        print(f"[GIL.spec] note: data/{name} is not there — the app will fetch it itself if it needs it")

ICON = SPEC_DIR / "GIL.icns"

a = Analysis(
    [str(SPEC_DIR / "entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        # Windows-only, or windows the Mac app doesn't use
        "tkinter", "customtkinter", "tkinterdnd2", "pyautogui", "pystray", "keyboard", "pygetwindow",
        "win32api", "win32gui", "win32con", "win32com", "pythoncom", "pywintypes", "winreg", "winsound",
        # things MediaPipe lists but the hand model never loads
        "jax", "jaxlib", "sentencepiece", "tensorflow", "torch", "scipy", "pandas", "IPython", "pytest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="GIL",
    console=False,                               # no Terminal window when opened from Finder; stdout still works from a shell
    argv_emulation=False,
    target_arch=None,                            # the chip this is built on
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="GIL")

app = BUNDLE(
    coll,
    name="GIL.app",
    icon=str(ICON) if ICON.is_file() else None,
    bundle_identifier="com.omri.gil",
    version=VERSION,
    info_plist={
        "CFBundleName": "GIL",
        "CFBundleDisplayName": "G.I.L.",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "11.0",
        "LSUIElement": False,                    # a Dock icon as well as the ◈: people look for an app in the Dock (clicking it opens the chat)
        "NSHighResolutionCapable": True,
        # the questions macOS asks the user; each must explain itself in plain words
        "NSCameraUsageDescription": "G.I.L. uses the camera to see your hand, so your gestures can control the Mac. "
                                    "The pictures stay on this Mac and are never saved or sent anywhere.",
        "NSMicrophoneUsageDescription": "G.I.L. uses the microphone so you can talk to it. Nothing is recorded unless you ask it to listen.",
        "NSAppleEventsUsageDescription": "G.I.L. asks other apps to do things for you, like opening a page or changing the volume.",
    },
)
