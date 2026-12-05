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


def face_test(argv: list[str]) -> int:
    """`G.I.L --face-test picture.jpg` — the whole face path without a camera: fetch the face files if needed, find the
    face(s) in the picture, register the biggest one the way the setup guide does (a picture from the browser page, as
    a data URL) and recognise it again. Exit code 0 = it worked. Run it with GIL_DATA_DIR pointing at a scratch folder."""
    import base64
    from . import paths
    paths.setup_environment()
    image = _arg(argv, "--face-test")
    if not image or not os.path.isfile(image):
        print("[face] no picture given (use --face-test picture.jpg)")
        return 2
    from . import faceonnx
    ok, msg = faceonnx.download_models(lambda done, total: None)
    print(f"[face] face files: {'ok' if ok else 'FAILED'} - {msg}")
    if not ok:
        return 1
    import cv2
    picture = cv2.imread(image)
    if picture is None:
        print("[face] the picture could not be read")
        return 2
    faces = faceonnx.FaceAnalysis(det_size=(320, 320)).get(picture)
    print(f"[face] faces found: {len(faces)}")
    for f in faces:
        vec = f.embedding
        print(f"[face]   box={[int(v) for v in f.bbox]} embedding={len(vec)} numbers, length {float((vec ** 2).sum() ** 0.5):.2f}")
    if not faces:
        return 1
    import face_id, face_login
    data_url = "data:image/jpeg;base64," + base64.b64encode(open(image, "rb").read()).decode("ascii")
    fid = face_id.FaceID()
    enrolled = face_login._enroll_frame(fid, data_url, "Test Person")
    seen = face_login._identify(fid, data_url)
    print(f"[face] registered: {enrolled}; recognised again: status={seen.get('status')} name={seen.get('name')} "
          f"confidence={float(seen.get('confidence') or 0):.2f}")
    return 0 if enrolled and seen.get("status") == "match" and seen.get("name") == "Test Person" else 1


def permissions_test(argv: list[str]) -> int:
    """`G.I.L --permissions-test` — what macOS says about each permission, and whether the system-library route works (the one
    that makes macOS list the app when a pyobjc wrapper is missing). It asks for nothing that is not already allowed."""
    from . import paths, permissions
    paths.setup_environment()
    print(f"[perm] running from: {paths.bundle_path() or 'source (no app bundle)'}")
    for kind in ("camera", "microphone", "accessibility", "screen", "input"):
        print(f"[perm] {kind}: {permissions.status(kind)}")
    answers = {"screen preflight": permissions._coregraphics_says("CGPreflightScreenCaptureAccess"),
               "input preflight": permissions._coregraphics_says("CGPreflightListenEventAccess")}
    if permissions.accessibility_status() == permissions.GRANTED:      # (a question would show a box; it is only asked when it can't)
        answers["accessibility question"] = permissions._ask_accessibility_with_the_system_library()
    for name, value in answers.items():
        print(f"[perm] system library, {name}: {value}")
    print(f"[perm] button list for the camera: {[v for v, _ in permissions.button_verbs('camera', 'denied')]}")
    return 0 if all(v is not None for v in answers.values()) else 1


def make_report(argv: list[str]) -> int:
    """`G.I.L --make-report` — the one-click problem report, made for real but not copied, shown or emailed. Prints where the file
    is and its first lines; exit 0 when it has every part."""
    from . import paths, report
    paths.setup_environment()
    out = report.send(_arg(argv, "--note", "report made by the build"), copy=lambda t: True, reveal=lambda p: True,
                      open_link=lambda u: True)
    print(f"[report] {out['message']}")
    path = out.get("path")
    if not path or not os.path.isfile(path):
        print("[report] no file was made")
        return 1
    text = open(path, encoding="utf-8").read()
    print(f"[report] file: {path} ({len(text)} characters)")
    missing = [h for h in ("== Setup progress ==", "== The camera ==", "== Files G.I.L. has made (names only) ==",
                           "== Anything about a crash ==", "== G.I.L.'s log", "self-check report") if h not in text]
    print("[report] parts missing: " + (", ".join(missing) or "none"))
    leak = [p for p in (str(paths.home()),) if len(p) > 1 and p in text]
    print("[report] home folder shown in the file: " + ("YES" if leak else "no"))
    if _arg(argv, "--print"):
        print(text)
    return 1 if missing or leak else 0


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"G.I.L. for Mac {VERSION}")
        return 0
    if "--face-test" in argv:
        return face_test(argv)
    if "--permissions-test" in argv:
        return permissions_test(argv)
    if "--make-report" in argv:
        return make_report(argv)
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
