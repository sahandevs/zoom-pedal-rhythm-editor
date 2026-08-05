"""Load rhythm firmware from the official Zoom updater EXE (pure Python)."""

from __future__ import annotations

import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pefile

from zoom_rhythm.pack import find_bin_resources, select_bin_resource
from zoom_rhythm.pedals import (
    DEFAULT_DOWNLOAD_URL,
    DEFAULT_PEDAL_ID,
    DOWNLOAD_PAGE,
    FOUR_PEDAL_MODELS,
    SUPPORTED_PEDALS,
    FourPedalModel,
    detect_pedal_model,
    download_help_text,
    pedal_by_id,
    validate_four_firmware,
)
from zoom_rhythm.platform_util import user_data_dir

__all__ = [
    "DEFAULT_DOWNLOAD_URL",
    "DOWNLOAD_PAGE",
    "FOUR_PEDAL_MODELS",
    "SUPPORTED_PEDALS",
    "FirmwareBundle",
    "cache_firmware",
    "detect_pedal_model",
    "download_firmware_zip",
    "download_help_text",
    "extract_bin_from_exe",
    "extract_bins_from_exe",
    "find_updater_in_zip",
    "load_firmware",
    "pedal_by_id",
    "read_cached_updater_path",
    "wine_install_hint",
]


@dataclass
class FirmwareBundle:
    """Rhythm + drum + boot blobs extracted from a stock updater."""

    updater_exe: Path
    bin129: bytes
    bin136: bytes
    bin139: bytes
    pedal: FourPedalModel | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "updater_exe": str(self.updater_exe),
            "bin129_size": len(self.bin129),
            "bin136_size": len(self.bin136),
            "bin139_size": len(self.bin139),
            "pedal": self.pedal.id if self.pedal else None,
            "pedal_name": self.pedal.name if self.pedal else None,
        }


def extract_bin_from_exe(exe_path: Path, bin_id: str) -> bytes:
    exe_path = exe_path.expanduser().resolve()
    pe = pefile.PE(str(exe_path), fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
    )
    targets = find_bin_resources(pe)
    target = select_bin_resource(targets, bin_id)
    return bytes(pe.get_data(target.rva, target.size))


def extract_bins_from_exe(exe_path: Path) -> tuple[bytes, bytes, bytes]:
    """Read BIN/129, BIN/136, and BIN/139 from a Zoom Four-series updater PE."""
    exe_path = exe_path.expanduser().resolve()
    if not exe_path.is_file():
        raise FileNotFoundError(f"updater not found: {exe_path}")
    b129 = extract_bin_from_exe(exe_path, "129")
    b136 = extract_bin_from_exe(exe_path, "136")
    b139 = extract_bin_from_exe(exe_path, "139")
    validate_four_firmware(b129, b136, b139)
    return b129, b136, b139


def load_firmware(updater_exe: Path) -> FirmwareBundle:
    updater_exe = updater_exe.expanduser().resolve()
    b129, b136, b139 = extract_bins_from_exe(updater_exe)
    pe_blob = updater_exe.read_bytes()
    return FirmwareBundle(
        updater_exe=updater_exe.resolve(),
        bin129=b129,
        bin136=b136,
        bin139=b139,
        pedal=detect_pedal_model(updater_exe, pe_blob=pe_blob),
    )


def cache_firmware(bundle: FirmwareBundle) -> Path:
    """Save extracted blobs under user data (for CLI/tools)."""
    cache = user_data_dir() / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "129").write_bytes(bundle.bin129)
    (cache / "136").write_bytes(bundle.bin136)
    (cache / "139").write_bytes(bundle.bin139)
    (cache / "updater.path").write_text(str(bundle.updater_exe) + "\n")
    if bundle.pedal:
        (cache / "pedal.id").write_text(bundle.pedal.id + "\n")
    return cache


def read_cached_updater_path() -> Path | None:
    p = user_data_dir() / "cache" / "updater.path"
    if not p.is_file():
        return None
    raw = p.read_text().strip()
    path = Path(raw)
    return path if path.is_file() else None


def find_updater_in_zip(zip_path: Path) -> Path:
    """Extract zip if needed and return path to Updater.exe inside."""
    zip_path = zip_path.expanduser().resolve()
    if not zip_path.is_file():
        raise FileNotFoundError(zip_path)
    dest = user_data_dir() / "zoom_fw" / zip_path.stem
    if not dest.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(dest)
    matches = list(dest.rglob("*Updater.exe")) + list(dest.rglob("*updater.exe"))
    if not matches:
        raise FileNotFoundError(f"no Updater.exe inside {zip_path}")
    return matches[0]


def download_firmware_zip(
    dest: Path | None = None,
    *,
    pedal_id: str = DEFAULT_PEDAL_ID,
) -> Path:
    """Download official Four-series Windows firmware zip for ``pedal_id``."""
    import urllib.request

    model = pedal_by_id(pedal_id)
    dest = dest or (user_data_dir() / f"{model.id.replace('-', '_').upper()}_v2.00_Win_E.zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        return dest
    req = urllib.request.Request(
        model.download_url,
        headers={
            "User-Agent": "zoom-rhythm/1.0",
            "Referer": model.support_url,
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        dest.write_bytes(resp.read())
    return dest


def wine_install_hint() -> str:
    if shutil.which("wine64") or shutil.which("wine"):
        return ""
    return (
        "On Linux you also need Wine to run the updater:\n"
        "  sudo apt install wine64   (Ubuntu/Debian)\n"
        "  sudo dnf install wine     (Fedora)\n"
        "Or copy the built updater to a Windows PC and run it there."
    )
