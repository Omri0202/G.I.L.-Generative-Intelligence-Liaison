"""
mac/cli.py — the same self-check, without any window:  `G.I.L --self-check`

Prints the report (and saves it as GIL-report.txt on the Desktop, ready to send). With
`--seconds N` it also turns the camera on for N seconds and says whether pictures and a hand arrived.
`--allow-no-camera` is for build machines, which have no camera: that alone is not a failure.
Exit code 0 = nothing broken.
"""

from __future__ import annotations

import os
import sys
import time

from . import VERSION


def _arg(argv, name, default=""):
    try:
        return argv[argv.index(name) + 1]
    except (ValueError, IndexError):
        return default


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"G.I.L. for Mac {VERSION}")
        return 0
    from . import checks, paths
    paths.setup_environment()
    seconds = float(_arg(argv, "--seconds", "0") or 0)
    allow_no_cam = "--allow-no-camera" in argv

    svc = None
    if seconds > 0:
        import gesture_service
        svc = gesture_service.get()
        print(svc.start())
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(0.5)
            r = checks.check_camera_live()
            if r.status in (checks.OK, checks.FAIL):
                break
        time.sleep(min(2.0, max(0.0, end - time.time())))        # a moment more for a hand to show up
    results = checks.run_all()
    if svc is not None:
        print(svc.stop())
    text = checks.report_text(results)
    print(text)
    out = _arg(argv, "--out")
    if not out and "--no-save" not in argv:
        out = os.path.join(os.path.expanduser("~"), "Desktop", "GIL-report.txt")
    if out:
        try:
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            print(f"\n(saved to {out})")
        except OSError as exc:
            print(f"\n(couldn't save the report: {exc})")
    skip = {"camera", "accessibility", "screen", "camera_live", "hand"} if allow_no_cam else set()
    bad = [r for r in results if r.status == checks.FAIL and r.id not in skip]
    return 1 if bad else 0
