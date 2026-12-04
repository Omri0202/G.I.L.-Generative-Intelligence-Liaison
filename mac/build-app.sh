#!/bin/bash
# Build GIL.app for the chip this Mac has, sign it, and zip it:  bash mac/build-app.sh
# Needs the packages from  bash mac/install-deps.sh  first. Output: dist-mac/GIL.app and dist-mac/GIL-mac-<chip>.zip
set -euo pipefail
PY="${PYTHON:-python3.12}"
cd "$(dirname "$0")/.."
ARCH="$(uname -m)"                # arm64 = Apple Silicon, x86_64 = Intel
OUT="dist-mac"
mkdir -p "$OUT" build-mac

# 1. the hand model (about 8 MB; not kept in the repository)
MODEL="data/hand_landmarker.task"
if [ ! -f "$MODEL" ] || [ "$(stat -f%z "$MODEL")" -lt 1000000 ]; then
  mkdir -p data
  curl -fL --retry 3 -o "$MODEL" \
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task"
fi

# 2. the icon
bash mac/make-icns.sh web_chat/gil_icon_512.png mac/GIL.icns || echo "(no icon: carrying on without one)"

# 3. the app
"$PY" -m PyInstaller --noconfirm --clean --distpath "$OUT" --workpath build-mac mac/gil-app.spec

# 4. sign it "ad hoc" (no Apple developer account). That is not a trusted signature — the person still opens it with
#    right-click > Open the first time — but it gives the app a stable identity, which macOS needs to remember the
#    Camera / Accessibility answers, and Apple-Silicon Macs refuse to run completely unsigned programs.
codesign --force --deep --sign - "$OUT/GIL.app"
codesign --verify --deep --strict "$OUT/GIL.app" && echo "signature ok"

# 5. zip it the way Finder does (a plain `zip` loses the app's links and permissions)
rm -f "$OUT/GIL-mac-$ARCH.zip"
(cd "$OUT" && ditto -c -k --sequesterRsrc --keepParent GIL.app "GIL-mac-$ARCH.zip")
ls -lh "$OUT/GIL-mac-$ARCH.zip"
