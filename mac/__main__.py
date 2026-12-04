"""`python -m mac` — the same as opening the app (used when running from source, and by the camera process)."""
import sys

from .app import main

if __name__ == "__main__":
    sys.exit(main())
