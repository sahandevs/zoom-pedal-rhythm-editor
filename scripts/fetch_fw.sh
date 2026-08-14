#!/usr/bin/env bash
# Download a Zoom Four-series v2.00 Windows firmware zip.
#
# Usage:
#   ./scripts/fetch_fw.sh                 # default: b1x-four
#   ./scripts/fetch_fw.sh g1-four
#   ZOOM_FW_URL=… ./scripts/fetch_fw.sh   # override URL entirely
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FW_DIR="$ROOT/fw"
mkdir -p "$FW_DIR"

PEDAL_ID="${1:-${ZOOM_PEDAL_ID:-b1x-four}}"

# Resolve URL / referer / zip name from the Python pedal registry unless overridden.
eval "$(
  cd "$ROOT"
  uv run python - "$PEDAL_ID" <<'PY'
import sys
from zoom_rhythm.pedals import FOUR_PEDAL_BY_ID, pedal_by_id

pid = sys.argv[1]
model = pedal_by_id(pid)
zip_name = model.download_url.rsplit("/", 1)[-1]
print(f"PEDAL_ID={model.id!r}")
print(f"URL={model.download_url!r}")
print(f"REF={model.support_url!r}")
print(f"OUT_NAME={zip_name!r}")
PY
)"

URL="${ZOOM_FW_URL:-$URL}"
REF="${ZOOM_FW_REFERER:-$REF}"
UA="${ZOOM_FW_UA:-Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36}"
OUT="$FW_DIR/${ZOOM_FW_OUT_NAME:-$OUT_NAME}"

if [[ -f "$OUT" ]]; then
  echo "already present: $OUT ($PEDAL_ID)"
else
  echo "downloading $PEDAL_ID → $URL"
  curl -fL -A "$UA" -e "$REF" -o "$OUT" "$URL"
fi

file "$OUT"
ls -lh "$OUT"
