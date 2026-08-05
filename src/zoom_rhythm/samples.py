"""Extract drum RAW samples from Zoom Four-series BIN/136."""

from __future__ import annotations

import struct
import wave
from dataclasses import dataclass
from pathlib import Path

BLOCK_SIZE = 4096
BLOCK_PAYLOAD = 4090
# Four-series drum FS allocates blocks in a fixed stride (next-ptrs are unreliable).
BLOCK_STRIDE = -9
SAMPLE_RATE = 44_100


@dataclass(frozen=True)
class SampleEntry:
    name: str
    address: int
    size: int
    table_offset: int


def parse_sample_table(data: bytes) -> list[SampleEntry]:
    """Parse .raw entries from the first file-table cluster in BIN/136."""
    entries: list[SampleEntry] = []
    seen: set[str] = set()
    # First filename cluster observed around this region on B1X Four v2.00.
    i = 0
    while i + 32 <= len(data):
        if data[i + 2 : i + 4] == b"\x01\xff" and b".raw" in data[i + 8 : i + 20]:
            addr = struct.unpack_from("<H", data, i)[0]
            size = struct.unpack_from("<I", data, i + 4)[0]
            name = data[i + 8 : i + 20].split(b"\x00", 1)[0].decode("ascii", "replace")
            if name.endswith(".raw") and name not in seen and 0 < size < len(data):
                seen.add(name)
                entries.append(SampleEntry(name, addr, size, i))
            i += 32
        else:
            i += 1
    return entries


def read_sample_bytes(data: bytes, entry: SampleEntry) -> bytes:
    """Read sample PCM using stride allocation (preferred for Four-series drums)."""
    out = bytearray()
    block = entry.address
    nblocks = len(data) // BLOCK_SIZE
    while len(out) < entry.size:
        if block < 0 or block >= nblocks:
            raise ValueError(f"{entry.name}: block {block} out of range")
        off = block * BLOCK_SIZE
        _prev, _nxt, dsz = struct.unpack_from("<HHH", data, off)
        remain = entry.size - len(out)
        if dsz <= BLOCK_PAYLOAD and remain <= dsz:
            take = remain
        else:
            take = min(BLOCK_PAYLOAD, remain)
        out.extend(data[off + 6 : off + 6 + take])
        if len(out) >= entry.size:
            break
        block += BLOCK_STRIDE
    return bytes(out[: entry.size])


def load_sample_bank(bin136: bytes) -> dict[str, bytes]:
    bank: dict[str, bytes] = {}
    for entry in parse_sample_table(bin136):
        bank[entry.name] = read_sample_bytes(bin136, entry)
    return bank


def list_sample_names(bin136: bytes) -> list[str]:
    return [e.name for e in parse_sample_table(bin136)]


def write_wav(path: Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


def normalize_pcm_peak(pcm: bytes, *, target_peak: int = 24_000) -> bytes:
    """Scale PCM so peaks stay below ``target_peak`` (prevents harsh clip bursts)."""
    if len(pcm) < 2:
        return pcm
    peak = 0
    for i in range(0, len(pcm), 2):
        v = abs(struct.unpack_from("<h", pcm, i)[0])
        if v > peak:
            peak = v
    if peak <= target_peak or peak == 0:
        return pcm
    scale = target_peak / peak
    out = bytearray(len(pcm))
    for i in range(0, len(pcm), 2):
        v = int(struct.unpack_from("<h", pcm, i)[0] * scale)
        v = max(-32768, min(32767, v))
        struct.pack_into("<h", out, i, v)
    return bytes(out)


def extract_all_samples(bin136_path: Path, out_dir: Path) -> list[Path]:
    data = bin136_path.read_bytes()
    bank = load_sample_bank(data)
    written: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, pcm in sorted(bank.items()):
        raw_path = out_dir / name
        raw_path.write_bytes(pcm)
        wav_path = out_dir / (Path(name).stem + ".wav")
        write_wav(wav_path, pcm)
        written.append(wav_path)
    return written
