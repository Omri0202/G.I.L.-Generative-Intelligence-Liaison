#!/bin/bash
# Make GIL.icns (the app's icon) from a PNG, with the Mac's own tools:  bash mac/make-icns.sh in.png out.icns
set -euo pipefail
SRC="${1:?a PNG to start from}"
OUT="${2:?where to write the .icns}"
SET="$(mktemp -d)/GIL.iconset"
mkdir -p "$SET"
for s in 16 32 128 256 512; do
  sips -z "$s" "$s" "$SRC" --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z "$((s * 2))" "$((s * 2))" "$SRC" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o "$OUT"
echo "made $OUT"
