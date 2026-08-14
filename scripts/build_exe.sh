#!/usr/bin/env bash
# Build a single-file zoom-rhythm executable (CLI + GUI).
#
# Usage:
#   ./scripts/build_exe.sh              # build for the current OS
#   ./scripts/build_exe.sh --windows    # cross-build a .exe on Linux via Wine
#   ./scripts/build_exe.sh --windows --windowed   # .exe without a console window
#
# Env overrides for the Wine cross-build:
#   ZOOM_BUILD_WINEPREFIX   Wine prefix to build in (default ~/.wine-zoom-build)
#   ZOOM_WIN_PYTHON_URL     tarball of a standalone Windows CPython (must include tkinter)
set -euo pipefail
cd "$(dirname "$0")/.."

NAME="zoom-rhythm"
ENTRY="src/zoom_rhythm/__main__.py"
TARGET="native"
WINDOWED=0

for arg in "$@"; do
  case "$arg" in
    --windows|--wine) TARGET="windows" ;;
    --native) TARGET="native" ;;
    --windowed|--noconsole) WINDOWED=1 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *)
      echo "unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

# --paths src keeps the build working even when zoom_rhythm is not installed
# into the interpreter doing the build (the Wine one never is).
COMMON=(
  --onefile
  --noconfirm
  --name "$NAME"
  --paths src
  --collect-all mido
  --collect-all tkinterdnd2
  --hidden-import rtmidi
  --hidden-import pefile
  --hidden-import zoom_rhythm.gui
  --hidden-import zoom_rhythm.cli
  --hidden-import zoom_rhythm.project
)

EXTRA=()
if [[ "$WINDOWED" == "1" ]]; then
  EXTRA+=(--noconsole)
fi

build_native() {
  uv sync --dev
  # Invoke as a module: console scripts in .venv/bin carry an absolute shebang
  # and stop working if the virtualenv is ever moved or copied.
  uv run python -m PyInstaller \
    "${COMMON[@]}" "${EXTRA[@]}" \
    --workpath build/native \
    --specpath build \
    "$ENTRY"

  if [[ "$OSTYPE" == msys* || "$OSTYPE" == cygwin* || "${OS:-}" == Windows_NT ]]; then
    OUT="dist/${NAME}.exe"
  else
    OUT="dist/${NAME}"
  fi
}

build_windows_via_wine() {
  local wine_bin wine_py py_root url tarball cache
  wine_bin="$(command -v wine64 || command -v wine || true)"
  if [[ -z "$wine_bin" ]]; then
    echo "wine not found — install wine64 to cross-build for Windows" >&2
    exit 1
  fi

  # python.org's installer cannot unpack its own cabinet under Wine (0x80070570),
  # so use the redistributable standalone build instead: it needs no installer
  # and still ships tkinter/tcl, which the GUI requires.
  url="${ZOOM_WIN_PYTHON_URL:-https://github.com/astral-sh/python-build-standalone/releases/download/20250409/cpython-3.12.10+20250409-x86_64-pc-windows-msvc-install_only.tar.gz}"
  wine_py='C:\PythonBuild\python.exe'

  export WINEPREFIX="${ZOOM_BUILD_WINEPREFIX:-$HOME/.wine-zoom-build}"
  export WINEDEBUG="${WINEDEBUG:--all}"
  export WINEDLLOVERRIDES="${WINEDLLOVERRIDES:-mscoree=d;mshtml=d}"
  py_root="$WINEPREFIX/drive_c/PythonBuild"

  mkdir -p "$WINEPREFIX"
  if [[ ! -f "$WINEPREFIX/system.reg" ]]; then
    echo "initializing Wine prefix: $WINEPREFIX"
    "$wine_bin" wineboot -u >/dev/null 2>&1 || true
  fi

  if ! "$wine_bin" "$wine_py" --version >/dev/null 2>&1; then
    cache="${XDG_CACHE_HOME:-$HOME/.cache}/zoom-rhythm"
    mkdir -p "$cache"
    tarball="$cache/$(basename "$url")"
    if [[ ! -f "$tarball" ]]; then
      echo "downloading Windows Python: $(basename "$url")"
      curl -fL --retry 3 -o "$tarball" "$url"
    fi
    echo "unpacking Windows Python into $py_root"
    mkdir -p "$py_root"
    tar xzf "$tarball" -C "$py_root" --strip-components=1
    "$wine_bin" "$wine_py" --version
  fi

  echo "installing build dependencies under Wine"
  "$wine_bin" "$wine_py" -m pip install --upgrade --quiet \
    pip pyinstaller mido pefile python-rtmidi tkinterdnd2

  "$wine_bin" "$wine_py" -m PyInstaller \
    "${COMMON[@]}" "${EXTRA[@]}" \
    --workpath build/windows \
    --specpath build \
    "$ENTRY"

  OUT="dist/${NAME}.exe"
}

if [[ "$TARGET" == "windows" && "$OSTYPE" != msys* && "$OSTYPE" != cygwin* ]]; then
  build_windows_via_wine
else
  build_native
fi

echo
echo "Built: $OUT"
echo "Usage:"
echo "  $OUT gui          # desktop UI"
echo "  $OUT --help       # CLI"
