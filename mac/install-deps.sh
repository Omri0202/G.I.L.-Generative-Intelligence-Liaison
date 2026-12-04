#!/bin/bash
# Install everything the Mac app is built from. Run from the project folder:  bash mac/install-deps.sh
# Uses python3.12 (or $PYTHON). See mac/requirements-mac.txt for why.
set -euo pipefail
PY="${PYTHON:-python3.12}"
cd "$(dirname "$0")/.."

"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r mac/requirements-mac.txt
# MediaPipe alone, without the packages it lists but never uses (a clashing OpenCV, jax, sentencepiece)
"$PY" -m pip install --no-deps mediapipe==0.10.21

"$PY" - <<'EOF'
import cv2, mediapipe, numpy
from mediapipe.tasks.python import vision          # the hand model's part of MediaPipe
print("OK  opencv", cv2.__version__, "· mediapipe", mediapipe.__version__, "· numpy", numpy.__version__)
# the rest of what G.I.L. is built from: voice, face recognition, the account, Google
import onnxruntime, sounddevice, speech_recognition, edge_tts, bcrypt, rumps, keyring
import googleapiclient, google_auth_oauthlib, spotipy, elevenlabs, anthropic
print("OK  onnxruntime", onnxruntime.__version__, "· sounddevice", sounddevice.__version__,
      "· SpeechRecognition", speech_recognition.__version__)
EOF
