"""Render Zoom rhythm patterns to PCM using extracted drum samples."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from zoom_rhythm.events import (
    click_sample_from_header,
    decode_click_train,
    extract_event_blob,
    find_metro_click_pattern,
    looks_like_click_train,
)
from zoom_rhythm.headers import PatternHeader
from zoom_rhythm.pattern_codec import TICKS_PER_QUARTER, decode_pattern_events
from zoom_rhythm.samples import SAMPLE_RATE, normalize_pcm_peak


@dataclass(frozen=True)
class Hit:
    tick: int
    sample: str
    velocity: float  # 0..1


def _click_velocity(sample: str, velocity: float) -> float:
    """Clicks clip harshly — keep them softer in preview."""
    if "Click" in sample:
        return min(velocity, 0.55)
    return velocity


def _mix_hit(buf: bytearray, offset: int, pcm: bytes, velocity: float) -> None:
    n = len(pcm) // 2
    for i in range(n):
        pos = offset + i * 2
        if pos + 1 >= len(buf):
            break
        src = struct.unpack_from("<h", pcm, i * 2)[0]
        dst = struct.unpack_from("<h", buf, pos)[0]
        mixed = int(dst + src * velocity * 0.45)
        mixed = max(-32768, min(32767, mixed))
        struct.pack_into("<h", buf, pos, mixed)


def ticks_to_samples(ticks: int, bpm: float) -> int:
    seconds_per_tick = (60.0 / bpm) / TICKS_PER_QUARTER
    return int(ticks * seconds_per_tick * SAMPLE_RATE)


def schedule_metro(header: PatternHeader) -> list[Hit]:
    """Deterministic metronome: Click.raw on each beat."""
    sample = click_sample_from_header(header)
    hits: list[Hit] = []
    beats = max(1, header.time_num) * max(1, header.bars)
    for i in range(beats):
        hits.append(Hit(tick=i * TICKS_PER_QUARTER, sample=sample, velocity=0.55))
    return hits


def schedule_click_train(header: PatternHeader, data: bytes) -> list[Hit]:
    """Decode GUIDE-style compact click streams."""
    blob = extract_event_blob(data, header)
    if not looks_like_click_train(blob.data):
        return []
    sample = click_sample_from_header(header)
    return [
        Hit(tick=tick, sample=sample, velocity=_click_velocity(sample, vel))
        for tick, vel in decode_click_train(blob.data)
    ]


def schedule_metro_click_train(data_129: bytes, default_sample: str = "Click.raw") -> list[Hit]:
    """Schedule hits from the compact 0019/0c19 metro click train if present."""
    found = find_metro_click_pattern(data_129)
    if found is None:
        return []
    hits: list[Hit] = []
    tick = 0
    blob = found.data
    i = 0
    while i + 1 < len(blob):
        if blob[i + 1] == 0xF0:
            break
        delta, sample_id = blob[i], blob[i + 1]
        tick += delta
        # 0x5f appears to be a bar/rest marker, not a sample trigger.
        if sample_id != 0x5F:
            vel = 1.0 if sample_id in (0x19, 0x18) else 0.8
            hits.append(Hit(tick=tick, sample=default_sample, velocity=vel))
        i += 2
    return hits


def schedule_tracker(header: PatternHeader, data_129: bytes) -> list[Hit]:
    """Decode groove streams as (sample:4|vol:4, skiptime) per issue #17."""
    blob = extract_event_blob(data_129, header)
    if not blob.looks_like_tracker or len(blob.data) < 4:
        return []

    kit = list(header.samples) + [""] * 9
    try:
        decoded = decode_pattern_events(blob.data)
    except ValueError:
        return []

    hits: list[Hit] = []
    for ph in decoded.hits:
        idx = ph.sample - 1
        sample = kit[idx] if 0 <= idx < 9 and kit[idx] else "Click.raw"
        vel = 0.2 + 0.8 * (ph.volume / 15.0)
        hits.append(
            Hit(
                tick=ph.tick,
                sample=sample,
                velocity=_click_velocity(sample, min(1.0, vel)),
            )
        )
    return hits


def schedule_pattern(header: PatternHeader, data_129: bytes) -> list[Hit]:
    name = header.name.lower()
    if name == "guide":
        hits = schedule_click_train(header, data_129)
        if hits:
            return hits
    blob = extract_event_blob(data_129, header)
    if looks_like_click_train(blob.data):
        hits = schedule_click_train(header, data_129)
        if hits:
            return hits
    if name.startswith("metro"):
        if len(blob.data) <= 32:
            hits = schedule_tracker(header, data_129)
            beats = max(1, header.time_num) * max(1, header.bars)
            if (
                hits
                and len(hits) >= beats - 1
                and all("Click" in h.sample for h in hits)
            ):
                return hits
        return schedule_metro(header)
    hits = schedule_tracker(header, data_129)
    if hits:
        return hits
    return schedule_metro(header)


def render_hits(
    hits: list[Hit],
    bank: dict[str, bytes],
    bpm: float,
    *,
    tail_ms: float = 200.0,
) -> bytes:
    if not hits:
        raise ValueError("no hits to render")
    max_tick = max(h.tick for h in hits)
    # one extra beat of silence + sample tails
    total_samples = ticks_to_samples(max_tick + TICKS_PER_QUARTER, bpm)
    total_samples += int(SAMPLE_RATE * (tail_ms / 1000.0))
    # include longest sample
    longest = max((len(bank.get(h.sample, b"")) for h in hits), default=0) // 2
    total_samples += longest
    buf = bytearray(total_samples * 2)
    missing: set[str] = set()
    for hit in hits:
        pcm = bank.get(hit.sample)
        if not pcm:
            missing.add(hit.sample)
            continue
        offset = ticks_to_samples(hit.tick, bpm) * 2
        vel = _click_velocity(hit.sample, hit.velocity)
        _mix_hit(buf, offset, pcm, vel)
    if missing:
        raise KeyError(f"missing samples: {sorted(missing)}")
    return normalize_pcm_peak(bytes(buf))


def render_pattern(
    header: PatternHeader,
    data_129: bytes,
    bank: dict[str, bytes],
    bpm: float,
) -> tuple[bytes, list[Hit]]:
    hits = schedule_pattern(header, data_129)
    pcm = render_hits(hits, bank, bpm)
    return pcm, hits
