"""Encode/decode Zoom groove event streams (mungewell / issue #17).

Layout after an optional previous-pattern ``xx F0`` end:

```text
config1  config2  0x00
(sample:4 | volume:4)  skiptime   # repeated
0xF0
```

* ``sample`` is 1-based kit slot (1..9)
* ``volume`` is 0..15
* ``skiptime`` is ticks to advance *after* this hit (0 = chord with next)
* tick resolution: 12 = one quarter note (same as stock 4/4 patterns)

On B1X Four v2.00 only a few slots (notably HipHop, Fusion) both use this
layout *and* have event length matching ``bars * beats * 12``. Prefer those
as ``--replace`` targets.
"""

from __future__ import annotations

from dataclasses import dataclass

TICKS_PER_QUARTER = 12


@dataclass(frozen=True)
class PatternHit:
    tick: int
    sample: int  # 1..9
    volume: int  # 0..15


@dataclass(frozen=True)
class DecodedPattern:
    config1: int
    config2: int
    hits: list[PatternHit]
    length_ticks: int
    raw: bytes

    def to_dict(self) -> dict:
        return {
            "config1": self.config1,
            "config2": self.config2,
            "length_ticks": self.length_ticks,
            "hits": [
                {"tick": h.tick, "sample": h.sample, "volume": h.volume}
                for h in self.hits
            ],
            "length": len(self.raw),
            "raw_hex": self.raw.hex(),
        }


def decode_pattern_events(blob: bytes, *, strict: bool = False) -> DecodedPattern:
    """Decode a groove blob (including trailing F0).

    When ``strict`` is True, require the mungewell preamble pad byte ``0x00``
    (rejects Dummy/metro-ish blobs that only accidentally parse).
    """
    if len(blob) < 4 or blob[-1] != 0xF0:
        raise ValueError("pattern blob must end with 0xF0 and be at least 4 bytes")
    start = 0
    if len(blob) >= 2 and blob[1] == 0xF0:
        start = 2
    if start + 3 > len(blob):
        raise ValueError("truncated pattern preamble")
    config1, config2, pad = blob[start], blob[start + 1], blob[start + 2]
    if pad != 0x00:
        if strict:
            raise ValueError(f"strict decode requires preamble pad 0x00, got 0x{pad:02x}")
    pos = start + 3
    tick = 0
    hits: list[PatternHit] = []
    while pos < len(blob) - 1:
        packed = blob[pos]
        if packed == 0xF0:
            break
        skiptime = blob[pos + 1]
        sample = (packed >> 4) & 0x0F
        volume = packed & 0x0F
        if sample:
            hits.append(PatternHit(tick=tick, sample=sample, volume=volume))
        tick += skiptime
        pos += 2
    return DecodedPattern(
        config1=config1,
        config2=config2,
        hits=hits,
        length_ticks=tick,
        raw=bytes(blob[start:]),
    )


def expected_length_ticks(time_num: int, time_den: int, bars: int) -> int:
    if bars < 1:
        raise ValueError("bars must be >= 1")
    if time_den == 4:
        return time_num * TICKS_PER_QUARTER * bars
    if time_den == 8:
        return time_num * (TICKS_PER_QUARTER // 2) * bars
    # Fallback: treat numerator as quarter-note beats.
    return time_num * TICKS_PER_QUARTER * bars


def encode_pattern_events(
    hits: list[PatternHit],
    *,
    config1: int = 0,
    config2: int = 0,
    length_ticks: int | None = None,
) -> bytes:
    """Encode hits into a groove blob ending with F0.

    Hits at the same tick are emitted together (skiptime 0 on all but the
    last at that tick), preserving input order within a tick. After the
    final hit group, skiptime advances to ``length_ticks`` when provided.
    """
    if not hits:
        raise ValueError("need at least one hit")
    for h in hits:
        if not 1 <= h.sample <= 9:
            raise ValueError(f"sample slot out of range: {h.sample}")
        if not 0 <= h.volume <= 15:
            raise ValueError(f"volume out of range: {h.volume}")

    # Stable: sort by tick only so simultaneous hit order is preserved.
    ordered = sorted(enumerate(hits), key=lambda iv: (iv[1].tick, iv[0]))
    ordered_hits = [h for _, h in ordered]
    max_tick = max(h.tick for h in ordered_hits)
    target_len = length_ticks if length_ticks is not None else max_tick
    if target_len < max_tick:
        raise ValueError("length_ticks shorter than last hit")

    groups: list[tuple[int, list[PatternHit]]] = []
    for h in ordered_hits:
        if not groups or groups[-1][0] != h.tick:
            groups.append((h.tick, [h]))
        else:
            groups[-1][1].append(h)

    out = bytearray([config1 & 0xFF, config2 & 0xFF, 0x00])
    for i, (tick, group) in enumerate(groups):
        if i + 1 < len(groups):
            advance = groups[i + 1][0] - tick
        else:
            advance = max(0, target_len - tick)
        for j, h in enumerate(group):
            packed = ((h.sample & 0x0F) << 4) | (h.volume & 0x0F)
            skiptime = advance if j == len(group) - 1 else 0
            if skiptime > 255:
                raise ValueError(f"skiptime {skiptime} exceeds 255 at tick {tick}")
            out.append(packed)
            out.append(skiptime)
    out.append(0xF0)
    return bytes(out)


def velocity_to_nibble(velocity: float) -> int:
    """Map 0..1 (or MIDI 1..127) velocity to Zoom's 0..15 nibble."""
    if velocity > 1.0:
        velocity = velocity / 127.0
    return max(0, min(15, int(round(velocity * 15))))
