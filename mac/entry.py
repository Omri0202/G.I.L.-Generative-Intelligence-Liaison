"""
mac/entry.py — what the packaged GIL.app runs when it is opened.

PyInstaller needs a plain script to start from. It does nothing but call mac.app.main(), which
looks at the first argument to decide whether this is the menu-bar app, the camera process
(`--camera-worker`) or the self-check (`--self-check`).
"""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()           # a packaged app starts helper processes by running itself again
    from mac.app import main
    sys.exit(main())
