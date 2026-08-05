"""Event-stream helpers for Zoom Four-series BIN/129 rhythm data.

Header u24 pointers map into the drum event region via mungewell's
``decode_patterns.py`` formula:

    file_offset = pointer_u24 - min_pointer + DRUM_DATA_OFFSET

Each pattern owns the byte range ``[file_offset, next_file_offset)`` where
``next_file_offset`` comes from the next larger pointer in the table.

Many slots begin with a 2-byte tail from the previous pattern (e.g. HipHop
starts ``16 C0`` before ``00 1d…``). Payload starts after that prefix.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from zoom_rhythm.headers import PatternHeader, iter_headers

# decode_patterns.py -D for G1/B1 Four v2.00
DRUM_DATA_OFFSET_V200 = 457_078

END_MARKERS = {0x03, 0x04, 0x06, 0x08, 0x0C}

# Legacy alias — prefer compute_load_base(data).
LOAD_BASE_V200 = 1_097_850


@dataclass(frozen=True)
class EventBlob:
    name: str
    pointer_u24: int
    file_offset: int
    data: bytes
    end_offset: int
    looks_like_tracker: bool
    slot_offset: int
    slot_end: int
    payload_offset: int

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["data_hex"] = self.data.hex()
        d["length"] = len(self.data)
        del d["data"]
        return d


def compute_load_base(data: bytes) -> int:
    headers = iter_headers(data)
    if not headers:
        return LOAD_BASE_V200
    first_ptr = min(h.pointer_u24 for h in headers)
    return first_ptr - DRUM_DATA_OFFSET_V200


def pointer_to_offset(
    pointer_u24: int,
    *,
    data: bytes | None = None,
    load_base: int | None = None,
) -> int:
    if load_base is None:
        if data is None:
            load_base = LOAD_BASE_V200
        else:
            load_base = compute_load_base(data)
    return pointer_u24 - load_base


def _sorted_slot_offsets(
    data: bytes,
    *,
    load_base: int | None = None,
) -> list[tuple[int, PatternHeader]]:
    if load_base is None:
        load_base = compute_load_base(data)
    rows = [
        (pointer_to_offset(h.pointer_u24, load_base=load_base), h)
        for h in iter_headers(data)
    ]
    return sorted(rows, key=lambda t: t[0])


def slot_bounds(
    data: bytes,
    header: PatternHeader,
    *,
    load_base: int | None = None,
) -> tuple[int, int]:
    """Return ``[start, end)`` file offsets for a pattern's event slot."""
    rows = _sorted_slot_offsets(data, load_base=load_base)
    fo = pointer_to_offset(header.pointer_u24, load_base=load_base or compute_load_base(data))
    for off, _h in rows:
        if off > fo:
            return fo, off
    return fo, len(data)


def payload_offset(data: bytes, slot_start: int, slot_end: int) -> int:
    """File offset where groove bytes begin inside a slot."""
    slot = data[slot_start:slot_end]
    if len(slot) < 4:
        return slot_start
    if slot[1] == 0xF0 and slot[0] in END_MARKERS:
        return slot_start + 2
    if slot[:3] == b"\x00\x00\x00":
        return slot_start
    idx = slot.find(b"\x00\x00\x00")
    if 0 < idx <= 8:
        return slot_start + idx
    # HipHop-style: 2-byte previous-pattern tail (e.g. 16 C0) then hits.
    if slot[0] != 0 or slot[1] not in (0, 0xF0):
        return slot_start + 2
    return slot_start


def _payload_end_in_slot(slot: bytes, pay_rel: int) -> int:
    """Exclusive end index within ``slot`` for the groove byte stream."""
    for i in range(len(slot) - 1, pay_rel, -1):
        if slot[i] == 0xF0 and slot[i - 1] in END_MARKERS:
            return i + 1
    f0 = slot.find(b"\xF0", pay_rel)
    if f0 >= 0:
        return f0 + 1
    return len(slot)


def extract_event_blob(
    data: bytes,
    header: PatternHeader,
    load_base: int | None = None,
    max_len: int = 4096,
) -> EventBlob:
    if load_base is None:
        load_base = compute_load_base(data)
    slot_start, slot_end = slot_bounds(data, header, load_base=load_base)
    if slot_start < 0 or slot_start >= len(data):
        return EventBlob(
            name=header.name,
            pointer_u24=header.pointer_u24,
            file_offset=slot_start,
            data=b"",
            end_offset=slot_start,
            looks_like_tracker=False,
            slot_offset=slot_start,
            slot_end=slot_end,
            payload_offset=slot_start,
        )

    pay_start = payload_offset(data, slot_start, slot_end)
    slot = data[slot_start:slot_end]
    pay_rel = pay_start - slot_start
    pay_end = slot_start + _payload_end_in_slot(slot, pay_rel)
    pay_end = min(pay_end, pay_start + max_len)
    blob = data[pay_start:pay_end]
    tracker = _looks_like_tracker(blob) if blob else False

    return EventBlob(
        name=header.name,
        pointer_u24=header.pointer_u24,
        file_offset=pay_start,
        data=blob,
        end_offset=pay_end,
        looks_like_tracker=tracker,
        slot_offset=slot_start,
        slot_end=slot_end,
        payload_offset=pay_start,
    )


def _looks_like_tracker(blob: bytes) -> bool:
    if len(blob) < 4:
        return False
    printable = sum(1 for b in blob if 32 <= b < 127)
    if printable / len(blob) > 0.5:
        return False
    return len(blob) >= 2 and blob[-1] == 0xF0


def decode_tracker_pairs(blob: bytes) -> list[tuple[int, int]]:
    """Best-effort decode as (delta, value) byte pairs until F0 terminator."""
    pairs: list[tuple[int, int]] = []
    i = 0
    if len(blob) >= 2 and blob[0] in END_MARKERS and blob[1] == 0xF0:
        i = 2
    while i + 1 < len(blob):
        a, b = blob[i], blob[i + 1]
        if b == 0xF0 and a in END_MARKERS:
            break
        if a == 0xF0:
            break
        pairs.append((a, b))
        i += 2
    return pairs


@dataclass(frozen=True)
class MetroClickPattern:
    """Compact metronome click train found in BIN/129 (see docs/format.md)."""

    offset: int
    data: bytes
    clicks_per_span: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "offset": self.offset,
            "data_hex": self.data.hex(),
            "length": len(self.data),
            "clicks_per_span": self.clicks_per_span,
        }


def find_metro_click_pattern(data: bytes) -> MetroClickPattern | None:
    needle = bytes.fromhex("0019005f")
    idx = data.find(needle)
    if idx < 0:
        return None
    end = data.find(b"\xf0", idx)
    if end < 0 or end - idx > 128:
        return None
    blob = data[idx : end + 1]
    clicks = blob.count(bytes.fromhex("0c19"))
    if blob.startswith(bytes.fromhex("0019")):
        clicks += 1
    return MetroClickPattern(offset=idx, data=blob, clicks_per_span=clicks)


def synthesize_metro_clicks(beats: int, bars: int = 2) -> bytes:
    if beats < 1 or beats > 16:
        raise ValueError("beats must be 1..16")
    if bars not in (1, 2):
        raise ValueError("bars must be 1 or 2")

    out = bytearray(bytes.fromhex("0019005f"))
    click = bytes.fromhex("0c19")
    out.extend(click * (beats - 1))
    if bars == 2:
        out.extend(bytes.fromhex("005f"))
        out.extend(click * (beats - 1))
    out.extend(bytes.fromhex("0cf0"))
    return bytes(out)


CLICK_TRAIN_MARKERS = frozenset({0x19, 0x18, 0x98, 0x9C})
CLICK_TRAIN_BAR_MARKERS = frozenset({0x5F, 0x9F})


def looks_like_click_train(data: bytes) -> bool:
    """True for compact (delta, value) click streams — not tracker pairs."""
    if len(data) < 8:
        return False
    if b"\x00\x5f" in data:
        return True
    if len(data) <= 32 and b"\x0c\x19" in data:
        return True
    return False


def click_sample_from_header(header: PatternHeader) -> str:
    for sample in header.samples:
        if sample and "Click" in sample:
            return sample
    if len(header.samples) >= 9 and header.samples[8]:
        return header.samples[8]
    return "Click.raw"


def decode_click_train(data: bytes) -> list[tuple[int, float]]:
    """Decode compact click train to ``[(tick, velocity), ...]``."""
    if len(data) < 4:
        return []
    start = 2 if len(data) >= 3 and data[:2] == b"\x00\x00" else 0
    tick = 0
    hits: list[tuple[int, float]] = []
    i = start
    while i + 1 < len(data):
        delta, value = data[i], data[i + 1]
        if value == 0xF0:
            break
        tick += delta
        if value in CLICK_TRAIN_MARKERS:
            vel = 1.0 if value in (0x19, 0x18, 0x9C) else 0.8
            hits.append((tick, vel))
        i += 2
    return hits
