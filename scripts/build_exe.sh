#!/usr/bin/env bash
# Build a single-file zoom-rhythm executable (CLI + GUI).
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --dev

NAME="zoom-rhythm"
ENTRY="src/zoom_rhythm/__main__.py"

COMMON=(
  --onefile
  --name "$NAME"
  --collect-all mido
  --hidden-import rtmidi
  --hidden-import zoom_rhythm.gui
  --hidden-import zoom_rhythm.cli
  --hidden-import zoom_rhythm.project
  --hidden-import pefile
  --collect-all tkinterdnd2
)

# Windows (Git Bash / MSYS / Cygwin) vs Linux / macOS
if [[ "${OSTYPE:-}" == msys* || "${OSTYPE:-}" == cygwin* || "${OS:-}" == Windows_NT ]]; then
  OUT="dist/${NAME}.exe"
  uv run pyinstaller "${COMMON[@]}" --noconsole "$ENTRY" || \
    uv run pyinstaller "${COMMON[@]}" "$ENTRY"
else
  OUT="dist/${NAME}"
  uv run pyinstaller "${COMMON[@]}" "$ENTRY"
fi

echo "Built: $OUT"
echo "Usage:"
echo "  $OUT gui          # desktop UI"
echo "  $OUT --help       # CLI"
