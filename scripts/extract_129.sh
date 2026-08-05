#!/usr/bin/env bash
# Extract BIN/129 from the B1X Four Windows updater (Linux).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FW_DIR="$ROOT/fw"
ZIP="$FW_DIR/B1X_FOUR_v2.00_Win_E.zip"
EXTRACTED="$FW_DIR/extracted"
BIN_OUT="$FW_DIR/bin/129"

if [[ ! -f "$ZIP" ]]; then
  echo "missing $ZIP — run scripts/fetch_fw.sh first" >&2
  exit 1
fi

mkdir -p "$EXTRACTED" "$FW_DIR/bin" "$FW_DIR/rsrc"
unzip -o "$ZIP" -d "$EXTRACTED"

EXE="$(find "$EXTRACTED" -iname '*Updater.exe' | head -n1)"
if [[ -z "$EXE" ]]; then
  echo "updater exe not found under $EXTRACTED" >&2
  exit 1
fi
echo "updater: $EXE"

cd "$ROOT"
uv run python - <<'PY'
from pathlib import Path
import pefile

root = Path("fw")
exe = next(Path("fw/extracted").rglob("*Updater.exe"))
pe = pefile.PE(str(exe), fast_load=True)
pe.parse_data_directories(
    directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
)
out_root = root / "rsrc" / exe.name.replace(" ", "_")
if out_root.exists():
    import shutil
    shutil.rmtree(out_root)
out_root.mkdir(parents=True)

found = None

def walk(entries, parts):
    global found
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
            if parts[:2] == ["BIN", "129"] or (
                len(parts) >= 1 and parts[0] == "BIN" and name == "129"
            ):
                # pefile path is Type/Name/Lang → BIN/129/1041
                pass
            if "BIN" in parts and ("129" in parts or name == "1041" and "129" in parts):
                found = dest
            if parts == ["BIN", "129"] or (len(parts) >= 2 and parts[0] == "BIN" and parts[1] == "129"):
                found = dest

walk(pe.DIRECTORY_ENTRY_RESOURCE.entries, [])

def copy_bin(name: str) -> None:
    cands = list(out_root.glob(f"BIN/{name}/*"))
    if not cands:
        raise SystemExit(f"BIN/{name} resource not found")
    # Prefer the largest language resource (full payload).
    src = max(cands, key=lambda p: p.stat().st_size)
    dst = Path(f"fw/bin/{name}")
    dst.write_bytes(src.read_bytes())
    print(f"wrote {dst} ({dst.stat().st_size} bytes) from {src}")

copy_bin("129")
copy_bin("136")
if b"Metro5" not in Path("fw/bin/129").read_bytes():
    raise SystemExit("extracted 129 does not contain Metro5")
if b"Kik1.raw" not in Path("fw/bin/136").read_bytes():
    raise SystemExit("extracted 136 does not contain Kik1.raw")
print("Metro5 + Kik1 markers OK")
PY

ls -lh "$FW_DIR/bin/"
