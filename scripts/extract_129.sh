#!/usr/bin/env bash
# Extract BIN/129, BIN/136, and BIN/139 from a Zoom Four-series Windows updater.
#
# Default zip is B1X Four (backward compatible). Pass a pedal id or path:
#   ./scripts/extract_129.sh
#   ./scripts/extract_129.sh g1x-four
#   ./scripts/extract_129.sh /path/to/Updater.exe
#   ./scripts/extract_129.sh --full-rsrc   # also dump full PE resource tree
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FW_DIR="$ROOT/fw"
EXTRACTED="$FW_DIR/extracted"
BIN_OUT="$FW_DIR/bin"
FULL_RSRC=0
TARGET=""

for arg in "$@"; do
  case "$arg" in
    --full-rsrc) FULL_RSRC=1 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *) TARGET="$arg" ;;
  esac
done

mkdir -p "$EXTRACTED" "$BIN_OUT"

cd "$ROOT"
uv run python - "$TARGET" "$FULL_RSRC" <<'PY'
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

from zoom_rhythm.firmware import extract_bins_from_exe, find_updater_in_zip
from zoom_rhythm.pack import default_stock_exe
from zoom_rhythm.pedals import DEFAULT_PEDAL_ID, detect_pedal_model, pedal_by_id

root = Path("fw")
extracted = root / "extracted"
bin_out = root / "bin"
target = sys.argv[1].strip()
full_rsrc = sys.argv[2] == "1"

exe: Path | None = None
if not target:
    # Prefer already-extracted updater; else unzip default B1X zip.
    try:
        exe = default_stock_exe(root)
    except FileNotFoundError:
        zip_path = root / "B1X_FOUR_v2.00_Win_E.zip"
        if not zip_path.is_file():
            raise SystemExit(
                f"missing {zip_path} — run scripts/fetch_fw.sh first"
            )
        exe = find_updater_in_zip(zip_path)
elif target.endswith(".zip") or Path(target).suffix.lower() == ".zip":
    exe = find_updater_in_zip(Path(target))
elif Path(target).is_file() and target.lower().endswith(".exe"):
    exe = Path(target).expanduser().resolve()
else:
    # Pedal id → look for matching zip under fw/, or download name from registry.
    model = pedal_by_id(target)
    zip_name = model.download_url.rsplit("/", 1)[-1]
    zip_path = root / zip_name
    if not zip_path.is_file():
        raise SystemExit(
            f"missing {zip_path} — run: scripts/fetch_fw.sh {model.id}"
        )
    dest = extracted / zip_path.stem
    if not dest.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(dest)
    matches = list(dest.rglob("*Updater.exe")) + list(dest.rglob("*updater.exe"))
    if not matches:
        raise SystemExit(f"no Updater.exe inside {zip_path}")
    exe = matches[0]

assert exe is not None
print(f"updater: {exe}")
model = detect_pedal_model(exe)
if model:
    print(f"detected: {model.name} ({model.id})")

# Ensure zip contents live under fw/extracted for pack/default_stock_exe.
if "extracted" not in exe.parts:
    # Copy/link into extracted so packing finds it.
    label = (model.id if model else DEFAULT_PEDAL_ID).replace("-", "_").upper()
    dest_dir = extracted / f"{label}_v2.00_Win_E"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_exe = dest_dir / exe.name
    if not dest_exe.is_file():
        shutil.copy2(exe, dest_exe)
        print(f"staged: {dest_exe}")
    exe = dest_exe

b129, b136, b139 = extract_bins_from_exe(exe)
bin_out.mkdir(parents=True, exist_ok=True)
(bin_out / "129").write_bytes(b129)
(bin_out / "136").write_bytes(b136)
(bin_out / "139").write_bytes(b139)
print(f"wrote {bin_out / '129'} ({len(b129)} bytes)")
print(f"wrote {bin_out / '136'} ({len(b136)} bytes)")
print(f"wrote {bin_out / '139'} ({len(b139)} bytes)")

if full_rsrc:
    import pefile

    pe = pefile.PE(str(exe), fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
    )
    out_root = root / "rsrc" / exe.name.replace(" ", "_")
    if out_root.exists():
        shutil.rmtree(out_root)
    out_root.mkdir(parents=True)

    def walk(entries, parts):
        for e in entries:
            if e.name is not None:
                name = (
                    e.name.string.decode(errors="replace")
                    if isinstance(e.name.string, bytes)
                    else str(e.name)
                )
            else:
                name = str(e.id)
            if hasattr(e, "directory"):
                walk(e.directory.entries, parts + [name])
            else:
                rva = e.data.struct.OffsetToData
                size = e.data.struct.Size
                data = pe.get_data(rva, size)
                dest = out_root.joinpath(*parts, name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)

    walk(pe.DIRECTORY_ENTRY_RESOURCE.entries, [])
    print(f"full PE resource dump: {out_root}")

print("BIN extract OK")
PY

ls -lh "$BIN_OUT/"
