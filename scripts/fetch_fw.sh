#!/usr/bin/env bash
# Download a Zoom Four-series v2.00 Windows firmware zip (Linux).
# Set ZOOM_FW_URL to any model, e.g. G1_FOUR, G1X_FOUR, B1_FOUR, or B1X_FOUR Win zip.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FW_DIR="$ROOT/fw"
mkdir -p "$FW_DIR"

URL="${ZOOM_FW_URL:-https://zoomcorp.com/documents/137/B1X_FOUR_v2.00_Win_E.zip}"
REF="${ZOOM_FW_REFERER:-https://zoomcorp.com/en/jp/multi-effects/bass-effects/b1-four-b1x-four/b1b1x-four-support/}"
UA="${ZOOM_FW_UA:-Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36}"
OUT="$FW_DIR/B1X_FOUR_v2.00_Win_E.zip"

if [[ -f "$OUT" ]]; then
  echo "already present: $OUT"
else
  echo "downloading $URL"
  curl -fL -A "$UA" -e "$REF" -o "$OUT" "$URL"
fi

file "$OUT"
ls -lh "$OUT"
