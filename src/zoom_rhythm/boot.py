"""BIN/139 boot splash version label patch.

Stock B1X Four v2.00 ``BIN/139`` is a 4096-byte block. The text under the ZOOM
logo comes from offset **4064** (stock ``2.00``; UI shows **v2.0**). The logo
bitmap itself is elsewhere — this module only rewrites the 4-character label.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Observed on stock B1X Four v2.00 updater resource BIN/139/1041.
VERSION_OFFSET = 4064
VERSION_LEN = 4
STOCK_VERSION = b"2.00"
EDITOR_BOOT_LABEL = "ZPRE"  # Zoom Pedal Rhythm Editor — 4 chars under boot logo
NUMERIC_VERSION_RE = re.compile(r"^\d\.\d\d$")


@dataclass(frozen=True)
class Boot139Check:
    ok: bool
    version: str
    stock: bool
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "version": self.version,
            "stock": self.stock,
            "warnings": self.warnings,
        }


def normalize_boot_version(text: str) -> bytes:
    raw = text.encode("ascii")
    if len(raw) != VERSION_LEN:
        raise ValueError(
            f"boot version must be exactly {VERSION_LEN} ASCII characters "
            f"(stock is '2.00'), got {len(raw)!r}: {text!r}"
        )
    if any(b < 0x20 or b > 0x7E for b in raw):
        raise ValueError(f"boot version must be printable ASCII: {text!r}")
    return raw


def read_boot_version(data: bytes) -> str:
    if len(data) < VERSION_OFFSET + VERSION_LEN:
        raise ValueError(
            f"BIN/139 too small ({len(data)} B) for version field @ {VERSION_OFFSET}"
        )
    return data[VERSION_OFFSET : VERSION_OFFSET + VERSION_LEN].decode("ascii")


def verify_boot_139(data: bytes) -> Boot139Check:
    """Validate a BIN/139 blob before packing (length/format only)."""
    version = read_boot_version(data)
    warnings: list[str] = []
    raw = version.encode("ascii")
    if raw != STOCK_VERSION:
        warnings.append(
            f"BIN/139 version is {version!r} (stock is '2.00'); "
            "non-stock labels are experimental."
        )
    if not NUMERIC_VERSION_RE.match(version):
        warnings.append(
            f"BIN/139 version {version!r} is not numeric N.NN; "
            "if boot hangs, reflash virgin stock."
        )
    return Boot139Check(
        ok=True,
        version=version,
        stock=raw == STOCK_VERSION,
        warnings=warnings,
    )


def patch_boot_version(data: bytes, text: str) -> tuple[bytes, dict[str, Any]]:
    new = normalize_boot_version(text)
    buf = bytearray(data)
    before = bytes(buf[VERSION_OFFSET : VERSION_OFFSET + VERSION_LEN])
    buf[VERSION_OFFSET : VERSION_OFFSET + VERSION_LEN] = new
    check = verify_boot_139(bytes(buf))
    report = {
        "offset": VERSION_OFFSET,
        "before": before.decode("ascii"),
        "after": new.decode("ascii"),
        "length": VERSION_LEN,
        "warnings": check.warnings,
        "notes": [
            "Only the 4-character label under the boot logo is changed.",
            "Pack with: zoom-rhythm pack --rhythm … --boot out/139.custom",
        ],
    }
    return bytes(buf), report


def make_editor_boot(data: bytes, label: str = EDITOR_BOOT_LABEL) -> bytes:
    """Patch BIN/139 boot splash label (default ``ZPRE``)."""
    patched, _ = patch_boot_version(data, label)
    return patched


@dataclass(frozen=True)
class BootPatchResult:
    source: Path
    output: Path
    before: str
    after: str
    offset: int
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "output": str(self.output),
            "offset": self.offset,
            "before": self.before,
            "after": self.after,
            "length": VERSION_LEN,
            "warnings": self.warnings,
        }


def patch_boot_file(
    src: Path,
    dst: Path,
    *,
    text: str,
) -> BootPatchResult:
    data = src.read_bytes()
    patched, report = patch_boot_version(data, text)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(patched)
    return BootPatchResult(
        source=src,
        output=dst,
        before=report["before"],
        after=report["after"],
        offset=VERSION_OFFSET,
        warnings=report.get("warnings", []),
    )


def default_boot_139(fw_root: Path = Path("fw")) -> Path:
    candidates = [
        fw_root / "bin" / "139",
    ]
    # Fall back to any extracted PE resource dump (legacy extract_129 --full-rsrc).
    rsrc = fw_root / "rsrc"
    if rsrc.is_dir():
        candidates.extend(sorted(rsrc.glob("*/BIN/139/*")))
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "BIN/139 not found — run scripts/extract_129.sh (writes fw/bin/139)"
    )
