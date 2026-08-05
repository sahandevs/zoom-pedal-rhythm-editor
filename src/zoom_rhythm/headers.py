"""Pattern header parsing for Zoom Four-series BIN/129 blobs.

Based on community reverse engineering in:
https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

# B1X / B1 / G1 / G1X Four v2.00 share the same pattern table location.
DEFAULT_HEADER_OFFSET_V200 = 407_304

NAME_LEN = 9
SAMPLE_SLOTS = 9
SAMPLE_NAME_LEN = 12
# name(9) + 9*12 samples + timeSig(2) + bars(1) + ptr(3) + term(1) = 124
HEADER_SIZE = NAME_LEN + SAMPLE_SLOTS * SAMPLE_NAME_LEN + 2 + 1 + 3 + 1
assert HEADER_SIZE == 124

MAX_PATTERNS = 80


@dataclass(frozen=True)
class PatternHeader:
    index: int
    offset: int
    name: str
    samples: list[str]
    time_num: int
    time_den: int
    bars: int
    pointer_bytes: bytes
    terminator: int
    raw: bytes

    @property
    def time_sig(self) -> str:
        return f"{self.time_num}/{self.time_den}"

    @property
    def pointer_u24(self) -> int:
        b = self.pointer_bytes
        return b[0] | (b[1] << 8) | (b[2] << 16)

    @property
    def pointer_hex(self) -> str:
        return self.pointer_bytes.hex()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["time_sig"] = self.time_sig
        d["pointer_u24"] = self.pointer_u24
        d["pointer_hex"] = self.pointer_hex
        d["raw_hex"] = self.raw.hex()
        del d["pointer_bytes"]
        del d["raw"]
        return d


def _c_string(data: bytes) -> str:
    if b"\x00" in data:
        data = data.split(b"\x00", 1)[0]
    return data.decode("ascii", errors="replace")


def parse_header(data: bytes, offset: int, index: int) -> PatternHeader:
    chunk = data[offset : offset + HEADER_SIZE]
    if len(chunk) < HEADER_SIZE:
        raise ValueError(f"truncated header at {offset}")

    name = _c_string(chunk[0:NAME_LEN])
    samples: list[str] = []
    pos = NAME_LEN
    for _ in range(SAMPLE_SLOTS):
        samples.append(_c_string(chunk[pos : pos + SAMPLE_NAME_LEN]))
        pos += SAMPLE_NAME_LEN

    time_num = chunk[pos]
    time_den = chunk[pos + 1]
    bars = chunk[pos + 2]
    pointer_bytes = bytes(chunk[pos + 3 : pos + 6])
    terminator = chunk[pos + 6]

    return PatternHeader(
        index=index,
        offset=offset,
        name=name,
        samples=samples,
        time_num=time_num,
        time_den=time_den,
        bars=bars,
        pointer_bytes=pointer_bytes,
        terminator=terminator,
        raw=bytes(chunk),
    )


def find_header_table_offset(data: bytes) -> int | None:
    """Locate pattern table by searching for known ASCII names."""
    for marker in (b"Dummy\x00", b"GUIDE\x00", b"Metro5\x00", b"8Beats1\x00"):
        idx = data.find(marker)
        if idx < 0:
            continue
        # Align to header start: Dummy is first header in v2.00
        if marker.startswith(b"Dummy"):
            return idx
        # Walk backward over C0-terminated headers
        start = idx
        while start >= HEADER_SIZE:
            prev = start - HEADER_SIZE
            if data[prev + HEADER_SIZE - 1] != 0xC0:
                break
            start = prev
        return start
    return None


def iter_headers(
    data: bytes,
    offset: int | None = None,
    max_patterns: int = MAX_PATTERNS,
) -> list[PatternHeader]:
    if offset is None:
        offset = find_header_table_offset(data)
        if offset is None:
            offset = DEFAULT_HEADER_OFFSET_V200

    headers: list[PatternHeader] = []
    for i in range(max_patterns):
        off = offset + i * HEADER_SIZE
        if off + HEADER_SIZE > len(data):
            break
        if data[off + HEADER_SIZE - 1] != 0xC0:
            break
        hdr = parse_header(data, off, i)
        if not hdr.name and not any(hdr.samples):
            break
        headers.append(hdr)
    return headers


def find_header_by_name(headers: list[PatternHeader], name: str) -> PatternHeader:
    for h in headers:
        if h.name == name:
            return h
    raise KeyError(f"pattern not found: {name!r}")


def dump_headers_jsonable(
    data: bytes,
    offset: int | None = None,
) -> dict[str, Any]:
    headers = iter_headers(data, offset=offset)
    used_offset = (
        headers[0].offset if headers else (offset or DEFAULT_HEADER_OFFSET_V200)
    )
    return {
        "header_offset": used_offset,
        "header_size": HEADER_SIZE,
        "count": len(headers),
        "patterns": [h.to_dict() for h in headers],
    }


def rebuild_header(
    name: str,
    samples: list[str],
    time_num: int,
    time_den: int,
    bars: int,
    pointer_bytes: bytes,
    terminator: int = 0xC0,
) -> bytes:
    """Serialize a 124-byte pattern header."""
    if len(pointer_bytes) != 3:
        raise ValueError("pointer_bytes must be 3 bytes")
    out = bytearray(HEADER_SIZE)
    name_b = name.encode("ascii")[: NAME_LEN - 1]
    out[0 : len(name_b)] = name_b

    pos = NAME_LEN
    for i in range(SAMPLE_SLOTS):
        slot = (samples[i] if i < len(samples) else "").encode("ascii")[
            : SAMPLE_NAME_LEN - 1
        ]
        out[pos : pos + len(slot)] = slot
        pos += SAMPLE_NAME_LEN

    out[pos] = time_num & 0xFF
    out[pos + 1] = time_den & 0xFF
    out[pos + 2] = bars & 0xFF
    out[pos + 3 : pos + 6] = pointer_bytes
    out[pos + 6] = terminator & 0xFF
    return bytes(out)
