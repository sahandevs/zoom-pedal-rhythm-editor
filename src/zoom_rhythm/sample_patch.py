"""Sample preview, validation, and in-place replacement in BIN/136."""

from __future__ import annotations

import audioop
import shutil
import struct
import subprocess
import tempfile
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from zoom_rhythm.samples import (
    BLOCK_PAYLOAD,
    BLOCK_SIZE,
    BLOCK_STRIDE,
    SAMPLE_RATE,
    SampleEntry,
    load_sample_bank,
    normalize_pcm_peak,
    parse_sample_table,
    read_sample_bytes,
    write_wav,
)

# Files we read directly; anything else goes through ffmpeg when installed.
NATIVE_AUDIO_SUFFIXES = {".wav", ".raw"}
COMMON_AUDIO_SUFFIXES = {
    ".wav",
    ".raw",
    ".mp3",
    ".flac",
    ".ogg",
    ".opus",
    ".m4a",
    ".aac",
    ".aiff",
    ".aif",
    ".wma",
    ".webm",
}


def audio_import_hint() -> str:
    if shutil.which("ffmpeg"):
        return ""
    return (
        "For MP3/FLAC/OGG/etc., install ffmpeg:\n"
        "  sudo apt install ffmpeg   (Ubuntu/Debian)\n"
        "  sudo dnf install ffmpeg   (Fedora)\n"
        "Or export your file as WAV."
    )


@dataclass(frozen=True)
class SampleInfo:
    name: str
    size: int
    frames: int
    duration_ms: float
    table_offset: int
    address: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ReplacementReport:
    name: str
    source: str
    input_bytes: int
    slot_capacity: int
    padded_bytes: int
    ok: bool
    errors: list[str]
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def catalog_samples(bin136: bytes) -> list[SampleInfo]:
    out: list[SampleInfo] = []
    for e in parse_sample_table(bin136):
        frames = e.size // 2
        out.append(
            SampleInfo(
                name=e.name,
                size=e.size,
                frames=frames,
                duration_ms=1000.0 * frames / SAMPLE_RATE,
                table_offset=e.table_offset,
                address=e.address,
            )
        )
    return sorted(out, key=lambda s: s.name.lower())


def find_sample_entry(bin136: bytes, name: str) -> SampleEntry:
    target = name if name.endswith(".raw") else f"{name}.raw"
    for e in parse_sample_table(bin136):
        if e.name.lower() == target.lower():
            return e
    raise KeyError(f"sample not in BIN/136: {name}")


def load_wav_pcm(path: Path, *, target_rate: int = SAMPLE_RATE) -> bytes:
    """Load WAV or raw PCM as mono 16-bit at ``target_rate``."""
    path = path.expanduser()
    if path.suffix.lower() == ".raw":
        pcm = path.read_bytes()
        if len(pcm) % 2 != 0:
            raise ValueError(f"{path.name}: raw PCM must be 16-bit (even length)")
        return pcm

    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        if width != 2:
            raise ValueError(f"{path.name}: need 16-bit WAV (got {width * 8}-bit)")
        pcm = w.readframes(w.getnframes())
    if channels == 2:
        pcm = audioop.tomono(pcm, 2, 0.5, 0.5)
    elif channels != 1:
        raise ValueError(f"{path.name}: need mono or stereo WAV")
    if rate != target_rate:
        pcm, _ = audioop.ratecv(pcm, 2, 1, rate, target_rate, None)
    return pcm


def _ffmpeg_to_pcm(path: Path, *, target_rate: int = SAMPLE_RATE) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        hint = audio_import_hint()
        raise RuntimeError(
            f"Cannot open {path.suffix or 'this file'} without ffmpeg.\n{hint}".strip()
        )
    tmp = Path(tempfile.gettempdir()) / f"zoom_import_{path.stem}.wav"
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-ac",
                "1",
                "-ar",
                str(target_rate),
                "-sample_fmt",
                "s16",
                str(tmp),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or "conversion failed").strip()
            raise RuntimeError(f"Could not convert {path.name}: {msg}")
        return load_wav_pcm(tmp, target_rate=target_rate)
    finally:
        tmp.unlink(missing_ok=True)


def load_sample_file(path: Path, *, target_rate: int = SAMPLE_RATE) -> bytes:
    """Load any supported audio file as mono 16-bit PCM at ``target_rate``."""
    path = path.expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    suffix = path.suffix.lower()
    if suffix in NATIVE_AUDIO_SUFFIXES:
        return load_wav_pcm(path, target_rate=target_rate)
    if suffix in COMMON_AUDIO_SUFFIXES or suffix:
        return _ffmpeg_to_pcm(path, target_rate=target_rate)
    return _ffmpeg_to_pcm(path, target_rate=target_rate)


def fit_pcm_to_slot(pcm: bytes, slot_size: int) -> tuple[bytes, str | None]:
    """Trim or pad PCM to exactly fit a firmware sample slot."""
    if slot_size <= 0:
        raise ValueError("invalid slot size")
    if len(pcm) % 2:
        pcm = pcm[:-1]
    if len(pcm) > slot_size:
        trimmed = pcm[:slot_size]
        ms = 1000.0 * (len(trimmed) // 2) / SAMPLE_RATE
        return trimmed, f"Trimmed to {ms:.0f} ms to fit the pedal slot."
    if len(pcm) < slot_size:
        padded = pcm + b"\x00" * (slot_size - len(pcm))
        if len(pcm) < slot_size * 0.05:
            return padded, "Sample is very short; the rest is silence."
        return padded, None
    return pcm, None


def import_sample_for_slot(
    entry: SampleEntry,
    path: Path,
    *,
    auto_fit: bool = True,
) -> tuple[bytes, ReplacementReport]:
    """Convert ``path`` to pedal-ready PCM and validate against ``entry``."""
    pcm = load_sample_file(path)
    notes: list[str] = []
    if auto_fit:
        pcm, note = fit_pcm_to_slot(pcm, entry.size)
        if note:
            notes.append(note)
    report = validate_sample_replacement(entry, pcm)
    report.source = str(path)
    for note in notes:
        if note not in report.warnings:
            report.warnings.append(note)
    return pcm, report


def validate_sample_replacement(
    entry: SampleEntry,
    pcm: bytes,
    *,
    min_fill_ratio: float = 0.05,
) -> ReplacementReport:
    errors: list[str] = []
    warnings: list[str] = []
    if len(pcm) % 2 != 0:
        errors.append("PCM must be 16-bit (even byte length)")
    if len(pcm) == 0:
        errors.append("empty PCM")
    if len(pcm) > entry.size:
        errors.append(
            f"PCM is {len(pcm)} bytes but slot {entry.name!r} only holds "
            f"{entry.size} bytes — trim or shorten the sample"
        )
    if entry.size and len(pcm) < entry.size * min_fill_ratio:
        warnings.append(
            f"PCM is much shorter than slot ({len(pcm)} vs {entry.size} B); "
            "tail will be zero-padded"
        )
    return ReplacementReport(
        name=entry.name,
        source="",
        input_bytes=len(pcm),
        slot_capacity=entry.size,
        padded_bytes=entry.size,
        ok=not errors,
        errors=errors,
        warnings=warnings,
    )


def write_sample_bytes(data: bytearray, entry: SampleEntry, pcm: bytes) -> None:
    """Overwrite sample PCM within the existing block allocation."""
    if len(pcm) > entry.size:
        raise ValueError(f"PCM {len(pcm)} exceeds slot capacity {entry.size}")
    padded = pcm + b"\x00" * (entry.size - len(pcm))
    block = entry.address
    pos = 0
    nblocks = len(data) // BLOCK_SIZE
    while pos < len(padded):
        if block < 0 or block >= nblocks:
            raise ValueError(f"{entry.name}: block {block} out of range")
        off = block * BLOCK_SIZE
        prev, nxt, dsz = struct.unpack_from("<HHH", data, off)
        remain = len(padded) - pos
        take = min(BLOCK_PAYLOAD, remain)
        new_dsz = remain if remain <= BLOCK_PAYLOAD else min(dsz, BLOCK_PAYLOAD)
        struct.pack_into("<HHH", data, off, prev, nxt, new_dsz)
        data[off + 6 : off + 6 + take] = padded[pos : pos + take]
        pos += take
        if pos >= len(padded):
            break
        block += BLOCK_STRIDE


def replace_sample(
    bin136: bytes,
    name: str,
    pcm: bytes,
    *,
    source: str = "",
) -> tuple[bytes, ReplacementReport]:
    data = bytearray(bin136)
    entry = find_sample_entry(data, name)
    report = validate_sample_replacement(entry, pcm)
    report.source = source
    if not report.ok:
        return bytes(data), report
    write_sample_bytes(data, entry, pcm)
    readback = read_sample_bytes(bytes(data), entry)
    if readback[: len(pcm)] != pcm:
        report.errors.append("write verification failed")
        report.ok = False
    return bytes(data), report


def replace_sample_file(
    bin136_path: Path,
    name: str,
    wav_path: Path,
    output: Path,
) -> ReplacementReport:
    data = bin136_path.read_bytes()
    entry = find_sample_entry(data, name)
    pcm, report = import_sample_for_slot(entry, wav_path, auto_fit=True)
    if not report.ok:
        return report
    patched, report = replace_sample(data, name, pcm, source=str(wav_path))
    if report.ok:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(patched)
    return report


def preview_sample_to_wav(bin136: bytes, name: str, wav_out: Path) -> SampleInfo:
    entry = find_sample_entry(bin136, name)
    pcm = normalize_pcm_peak(read_sample_bytes(bin136, entry))
    write_wav(wav_out, pcm)
    return next(i for i in catalog_samples(bin136) if i.name == entry.name)


def preview_bank_summary(bin136: bytes) -> dict[str, Any]:
    return {
        "count": len(parse_sample_table(bin136)),
        "samples": [s.to_dict() for s in catalog_samples(bin136)],
        "loaded": sorted(load_sample_bank(bin136).keys()),
    }
