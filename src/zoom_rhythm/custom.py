"""Build custom Zoom rhythms and inject them into BIN/129."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoom_rhythm.events import END_MARKERS, extract_event_blob, pointer_to_offset
from zoom_rhythm.gpif import GpBar, extract_drum_bar, extract_drum_bars
from zoom_rhythm.headers import (
    HEADER_SIZE,
    find_header_by_name,
    iter_headers,
    rebuild_header,
)
from zoom_rhythm.pattern_codec import (
    PatternHit,
    decode_pattern_events,
    encode_pattern_events,
    expected_length_ticks,
    velocity_to_nibble,
)

# Preferred kit layout for imported grooves (9 slots, last often Click).
# Slots mirror common Four-series kits so ambients line up with HipHop.
DEFAULT_KIT = [
    "Kik1.raw",  # 1
    "SnrAmb.raw",  # 2
    "Snr1.raw",  # 3
    "",  # 4
    "HHC.raw",  # 5
    "HHO.raw",  # 6 — open hat as crash (no Crash.raw on Four)
    "HHCAmb.raw",  # 7
    "KikAmb.raw",  # 8
    "Click.raw",  # 9
]

# Primary slot (1-based) → ambient slot, matching stock HipHop layering.
AMBIENT_PAIRS = {
    1: 8,  # Kik1 → KikAmb
    3: 2,  # Snr1 → SnrAmb
    5: 7,  # HHC → HHCAmb
}

SAMPLE_ALIASES = {
    "Kik2.raw": "Kik1.raw",
    "Snr2.raw": "Snr1.raw",
    "Snr3.raw": "Snr1.raw",
    "Snr4.raw": "Snr1.raw",
    "Rim.raw": "Snr1.raw",
    "RimAmb.raw": "SnrAmb.raw",
    "Clap.raw": "Snr1.raw",
    "ClapAmb.raw": "SnrAmb.raw",
    "HHF.raw": "HHC.raw",
    "TomF.raw": "Kik1.raw",
    "TomL.raw": "Snr1.raw",
    "TomH.raw": "Snr1.raw",
    "Tamb.raw": "HHC.raw",
}

# Strict mungewell decode + header tick match on B1X Four v2.00.
RECOMMENDED_REPLACE = ("HipHop", "Fusion")
# Slots whose pattern region fills the groove area (no shared tail data after F0).
LARGE_REPLACE_CANDIDATES = (
    "Samba1",
    "Pop",
    "Funk1",
    "Funk2",
    "16Beats3",
    "Country",
    "Shuffle2",
    "Disco",
    "PopRock",
    "Samba2",
    "R&B1",
)

# Stock BIN/129 only uses bars=1 (Metro) or bars=2; custom 7/4 cycles may use 4.
MAX_HEADER_BARS = 2
MAX_HEADER_BARS_7_4 = 4

# GM crash cymbals → HHO.raw (B1X Four has no Crash.raw sample).
CRASH_MIDIS = frozenset({49, 51, 52, 53, 55, 57})
CLOSED_HH_MIDI = 42
VOLUME_NUDGE: dict[int, int] = {42: -3}
CRASH_VOLUME = 15  # max nibble — crash must cut through the kit


def _slot_has_tail(data: bytes, stock_blob) -> bool:
    slot_start = stock_blob.slot_offset
    slot_end = stock_blob.slot_end
    pay_rel = stock_blob.payload_offset - slot_start
    region_len = slot_end - slot_start
    pattern_end_rel = pay_rel + len(stock_blob.data)
    slot_tail = data[slot_end - 2 : slot_end]
    return (
        pattern_end_rel < region_len
        and len(slot_tail) == 2
        and slot_tail[1] == 0xF0
        and slot_tail[0] in END_MARKERS
    )


def slot_payload_capacity(data: bytes, replace: str) -> int:
    """Bytes available for in-place groove overwrite (stock pattern region only).

    Many pointer slots span extra bytes after the ``… F0`` groove stream (lookup
    tables, template text, next-pattern glue). Only ``len(stock_blob.data)`` may
    be wiped — never the trailing slot bytes.
    """
    headers = iter_headers(data)
    target = find_header_by_name(headers, replace)
    stock_blob = extract_event_blob(data, target)
    pattern_len = len(stock_blob.data)
    if _slot_has_tail(data, stock_blob):
        return max(0, pattern_len - 2)
    return pattern_len


def pick_replace_slot(data: bytes, encoded_len: int, *, prefer: str = "HipHop") -> str:
    """Choose a stock slot large enough for ``encoded_len`` bytes of groove data."""
    order = [prefer] + [n for n in RECOMMENDED_REPLACE if n != prefer]
    order += [n for n in LARGE_REPLACE_CANDIDATES if n not in order]
    for name in order:
        try:
            if slot_payload_capacity(data, name) >= encoded_len:
                return name
        except (KeyError, ValueError):
            continue
    raise ValueError(
        f"no stock groove slot fits {encoded_len} bytes; "
        f"try shortening the pattern or use --no-ambients"
    )


def estimate_pattern_capacity_need(
    time_num: int,
    time_den: int,
    bars: int,
    *,
    dense: bool = True,
) -> int:
    """Rough groove blob size (bytes) from meter — for slot suggestions."""
    ticks = expected_length_ticks(time_num, time_den, bars)
    factor = 0.45 if dense else 0.32
    return max(48, int(ticks * factor) + 8)


def suggest_replace_slot(
    data: bytes,
    *,
    time_num: int,
    time_den: int,
    bars: int,
    current: str | None = None,
    encoded_len: int | None = None,
    for_metro: bool = False,
) -> dict[str, Any]:
    """Suggest a stock slot that fits the meter and pattern size."""
    if for_metro and time_num == 7 and time_den == 4:
        return {
            "suggested": "Metro5",
            "current": current,
            "current_fits": current == "Metro5",
            "min_capacity": 24,
            "alternatives": ["Metro5"],
            "message": "7/4 metronome replaces the Metro5 slot.",
        }

    min_cap = encoded_len or estimate_pattern_capacity_need(time_num, time_den, bars)
    headers = [h for h in iter_headers(data) if h.name.strip() and h.name != "Dummy"]

    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for h in headers:
        try:
            cap = slot_payload_capacity(data, h.name)
        except (KeyError, ValueError):
            continue
        if cap < min_cap:
            continue
        score = cap // 5
        meta: dict[str, Any] = {
            "cap": cap,
            "time_sig": h.time_sig,
            "bars": h.bars,
        }
        if h.time_num == time_num and h.time_den == time_den:
            score += 120
        elif h.time_num == time_num:
            score += 50
        if h.bars == bars:
            score += 60
        elif time_num == 7 and bars >= 4 and h.bars == 2 and h.time_den == 4:
            score += 40
        assess = assess_replace_target(data, h.name)
        meta["safe"] = bool(assess.get("ok"))
        if meta["safe"]:
            score += 50
            if h.name in RECOMMENDED_REPLACE:
                score += 40
        elif h.name in LARGE_REPLACE_CANDIDATES:
            score += 25
        if h.name in ("GUIDE", "Metro", "Metro3", "Metro4", "Metro5"):
            score -= 80
        if current and h.name == current:
            score += 15
        ranked.append((score, h.name, meta))

    ranked.sort(key=lambda row: (-row[0], row[1]))
    suggested = ranked[0][1] if ranked else None

    if time_num == 7 and time_den == 4 and bars >= 2:
        try:
            if slot_payload_capacity(data, "Samba1") >= min_cap:
                suggested = "Samba1"
        except (KeyError, ValueError):
            pass

    current_fits = False
    if current:
        try:
            current_fits = slot_payload_capacity(data, current) >= min_cap
            if current in ("GUIDE", "Metro", "Metro3", "Metro4", "Metro5") and not for_metro:
                current_fits = False
        except (KeyError, ValueError):
            current_fits = False

    sig = f"{time_num}/{time_den}"
    bar_word = f"{bars} bar{'s' if bars != 1 else ''}"
    if suggested is None:
        message = (
            f"No stock slot fits {sig} × {bar_word} (~{min_cap} bytes needed). "
            "Try fewer bars or a simpler groove."
        )
    elif current and current != suggested and not current_fits:
        message = (
            f"For {sig} × {bar_word}, use “{suggested}” instead of “{current}” "
            f"(~{min_cap} B needed; {current} is too small or a click slot)."
        )
    elif current and current != suggested and current_fits:
        message = (
            f"For {sig} × {bar_word}, “{suggested}” is a better match, "
            f"but “{current}” may work if the groove stays short."
        )
    elif suggested:
        message = f"For {sig} × {bar_word}, “{suggested}” is the best slot."
    else:
        message = ""

    return {
        "suggested": suggested,
        "current": current,
        "current_fits": current_fits,
        "min_capacity": min_cap,
        "alternatives": [name for _s, name, _m in ranked[:6]],
        "message": message,
    }


def _apply_volume_nudge(midi: int, volume: int) -> int:
    if midi in CRASH_MIDIS:
        return CRASH_VOLUME
    delta = VOLUME_NUDGE.get(midi, 0)
    return max(0, min(15, volume + delta))


@dataclass
class CustomRhythm:
    name: str
    time_num: int
    time_den: int
    bars: int
    kit: list[str]
    hits: list[PatternHit]
    length_ticks: int
    source: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "time_sig": f"{self.time_num}/{self.time_den}",
            "time_num": self.time_num,
            "time_den": self.time_den,
            "bars": self.bars,
            "kit": self.kit,
            "length_ticks": self.length_ticks,
            "hits": [
                {"tick": h.tick, "sample": h.sample, "volume": h.volume}
                for h in self.hits
            ],
            "source": self.source,
        }

    def encode(self) -> bytes:
        return encode_pattern_events(
            self.hits,
            length_ticks=self.length_ticks,
        )


def with_time_signature(
    rhythm: CustomRhythm,
    *,
    time_num: int,
    time_den: int,
    bars: int,
) -> CustomRhythm:
    """Apply pedal header time signature (may trim hits past the new length)."""
    from dataclasses import replace

    header_bars = bars
    if time_num == 7 and time_den == 4 and bars > 1:
        header_bars = min(bars, 4)
    length_ticks = expected_length_ticks(time_num, time_den, bars)
    hits = [h for h in rhythm.hits if h.tick < length_ticks]
    return replace(
        rhythm,
        time_num=time_num,
        time_den=time_den,
        bars=header_bars,
        length_ticks=length_ticks,
        hits=hits,
    )


def _kit_index(kit: list[str], sample: str) -> int:
    """Return 1-based sample slot, adding into an empty kit slot if needed."""
    sample = SAMPLE_ALIASES.get(sample, sample)
    if sample in kit:
        return kit.index(sample) + 1
    for i, slot in enumerate(kit):
        if not slot and i < len(kit) - 1:
            kit[i] = sample
            return i + 1
    for i, slot in enumerate(kit[:-1]):
        if slot in ("", sample):
            kit[i] = sample
            return i + 1
    kit[0] = sample
    return 1


def _ensure_bar_end_kicks(
    hits: list[PatternHit],
    *,
    bar_len: int,
    bar_count: int,
    kick_slot: int,
) -> None:
    """GP even bars (8, 10, …) notate snare on beat 6; keep the kick too."""
    beat5 = bar_len - 24
    beat6 = bar_len - 12
    for bar_index in range(bar_count):
        base = bar_index * bar_len
        local = [
            h
            for h in hits
            if h.sample == kick_slot and base <= h.tick < base + bar_len
        ]
        local_ticks = {h.tick - base for h in local}
        if beat5 in local_ticks and beat6 not in local_ticks:
            vol = next(h.volume for h in local if h.tick - base == beat5)
            hits.append(
                PatternHit(tick=base + beat6, sample=kick_slot, volume=vol)
            )


def _add_ambients(hits: list[PatternHit]) -> list[PatternHit]:
    """Layer KikAmb/HHCAmb/SnrAmb like stock grooves (same tick, lower vol)."""
    out: list[PatternHit] = []
    for h in hits:
        out.append(h)
        amb = AMBIENT_PAIRS.get(h.sample)
        if amb is None:
            continue
        # Avoid duplicate ambient if already present at this tick.
        if any(x.tick == h.tick and x.sample == amb for x in hits):
            continue
        out.append(
            PatternHit(
                tick=h.tick,
                sample=amb,
                volume=max(0, h.volume - 3),
            )
        )
    return out


def rhythm_from_gp_bars(
    bars: list[GpBar],
    *,
    name: str = "Balatro7",
    kit: list[str] | None = None,
    ambients: bool = True,
    crash_only_first_bar: bool = True,
) -> CustomRhythm:
    """Build a multi-bar rhythm from consecutive Guitar Pro drum bars."""
    if not bars:
        raise ValueError("need at least one bar")
    if len(name.encode("ascii")) > 8:
        raise ValueError("pattern name must be ≤ 8 ASCII chars (9-byte field)")

    kit_out = list(kit or DEFAULT_KIT)
    while len(kit_out) < 9:
        kit_out.append("")
    kit_out = kit_out[:9]
    if not kit_out[-1]:
        kit_out[-1] = "Click.raw"

    bar_len = expected_length_ticks(bars[0].time_num, bars[0].time_den, 1)
    hits: list[PatternHit] = []
    for bar_index, bar in enumerate(bars):
        if bar.length_ticks != bar_len:
            raise ValueError(
                f"bar {bar.bar_number} length {bar.length_ticks} != {bar_len}"
            )
        tick_base = bar_index * bar_len
        for gh in bar.hits:
            if crash_only_first_bar and bar_index > 0 and gh.midi in CRASH_MIDIS:
                continue
            slot = _kit_index(kit_out, gh.sample)
            vol = _apply_volume_nudge(
                gh.midi, velocity_to_nibble(gh.velocity)
            )
            hits.append(
                PatternHit(
                    tick=tick_base + gh.tick,
                    sample=slot,
                    volume=vol,
                )
            )

    kick_slot = _kit_index(kit_out, "Kik1.raw")
    _ensure_bar_end_kicks(
        hits,
        bar_len=bar_len,
        bar_count=len(bars),
        kick_slot=kick_slot,
    )

    if ambients:
        hits = _add_ambients(hits)

    length_ticks = bar_len * len(bars)
    cycle_bars = len(bars)
    # Firmware loops when decoded ticks == header bars × beats × 12 (stock
    # grooves always match). Use up to 4 header bars for multi-bar 7/4 cycles.
    if bars[0].time_num == 7 and bars[0].time_den == 4:
        header_bars = min(cycle_bars, MAX_HEADER_BARS_7_4)
    else:
        header_bars = min(cycle_bars, MAX_HEADER_BARS)
    return CustomRhythm(
        name=name,
        time_num=bars[0].time_num,
        time_den=bars[0].time_den,
        bars=header_bars,
        kit=kit_out,
        hits=hits,
        length_ticks=length_ticks,
        source={
            "bars": [b.to_dict() for b in bars],
            "cycle_bars": len(bars),
            "crash_only_first_bar": crash_only_first_bar,
        },
    )


def rhythm_from_gp_bar(
    bar: GpBar,
    *,
    name: str = "Balatro7",
    kit: list[str] | None = None,
    ambients: bool = True,
) -> CustomRhythm:
    if len(name.encode("ascii")) > 8:
        raise ValueError("pattern name must be ≤ 8 ASCII chars (9-byte field)")
    kit_out = list(kit or DEFAULT_KIT)
    while len(kit_out) < 9:
        kit_out.append("")
    kit_out = kit_out[:9]
    if not kit_out[-1]:
        kit_out[-1] = "Click.raw"

    hits: list[PatternHit] = []
    for gh in bar.hits:
        slot = _kit_index(kit_out, gh.sample)
        hits.append(
            PatternHit(
                tick=gh.tick,
                sample=slot,
                volume=_apply_volume_nudge(
                    gh.midi, velocity_to_nibble(gh.velocity)
                ),
            )
        )
    if ambients:
        hits = _add_ambients(hits)

    length = bar.length_ticks
    expected = expected_length_ticks(bar.time_num, bar.time_den, 1)
    if length != expected:
        # Prefer header-derived length when GP duration rounding drifts.
        length = expected

    return CustomRhythm(
        name=name,
        time_num=bar.time_num,
        time_den=bar.time_den,
        bars=1,
        kit=kit_out,
        hits=hits,
        length_ticks=length,
        source=bar.to_dict(),
    )


def load_rhythm_json(path: Path) -> CustomRhythm:
    data = json.loads(path.read_text())
    hits = [
        PatternHit(tick=h["tick"], sample=h["sample"], volume=h["volume"])
        for h in data["hits"]
    ]
    return CustomRhythm(
        name=data["name"],
        time_num=int(data["time_num"]),
        time_den=int(data["time_den"]),
        bars=int(data.get("bars", 1)),
        kit=list(data["kit"]),
        hits=hits,
        length_ticks=int(data["length_ticks"]),
        source=data.get("source", {}),
    )


def assess_replace_target(data: bytes, name: str) -> dict[str, Any]:
    """Score whether ``name`` is a safe in-place event overwrite target."""
    headers = iter_headers(data)
    target = find_header_by_name(headers, name)
    blob = extract_event_blob(data, target)
    report: dict[str, Any] = {
        "name": name,
        "time_sig": target.time_sig,
        "bars": target.bars,
        "event_len": len(blob.data),
        "recommended": name in RECOMMENDED_REPLACE,
        "ok": False,
        "reasons": [],
    }
    if not blob.data:
        report["reasons"].append("empty event blob")
        return report
    if len(blob.data) < 64:
        report["reasons"].append(f"event blob too small ({len(blob.data)} B)")
        return report
    head = blob.data[:8]
    if head and all(32 <= b < 127 for b in head):
        report["reasons"].append(f"pointer lands on ASCII: {head!r}")
        return report
    slot_raw = data[blob.slot_offset : blob.slot_end]
    if b"instance" in slot_raw or (b"{" in slot_raw and b"}" in slot_raw):
        report["reasons"].append("slot contains ASCII template text")
        return report
    try:
        decoded = decode_pattern_events(blob.data, strict=False)
    except ValueError as e:
        report["reasons"].append(f"decode failed: {e}")
        return report
    expected = expected_length_ticks(target.time_num, target.time_den, target.bars)
    report["decoded_ticks"] = decoded.length_ticks
    report["expected_ticks"] = expected
    report["config"] = [decoded.config1, decoded.config2]
    if decoded.length_ticks != expected:
        report["reasons"].append(
            f"tick length {decoded.length_ticks} != header expectation {expected}"
        )
        return report
    if len(decoded.hits) < 20:
        report["reasons"].append(f"too few decoded hits ({len(decoded.hits)})")
        return report
    report["ok"] = True
    return report


def list_safe_replace_targets(data: bytes) -> list[str]:
    return [
        name
        for name in RECOMMENDED_REPLACE
        if assess_replace_target(data, name).get("ok")
    ]


def _validate_kit_samples(kit: list[str], bank_names: set[str] | None) -> None:
    """Community warning: undefined sample names can crash boot."""
    if bank_names is None:
        return
    missing = sorted({s for s in kit if s and s not in bank_names})
    if missing:
        raise ValueError(
            "kit references samples not present in BIN/136 (device may crash): "
            + ", ".join(missing)
        )


def inject_custom_rhythm(
    data: bytes,
    rhythm: CustomRhythm,
    *,
    replace: str = "HipHop",
    force: bool = False,
    sample_bank_names: set[str] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Overwrite ``replace`` pattern header + event blob with ``rhythm``."""
    buf = bytearray(data)
    headers = iter_headers(bytes(buf))
    target = find_header_by_name(headers, replace)
    stock_blob = extract_event_blob(data, target)

    _validate_kit_samples(rhythm.kit, sample_bank_names)

    assessment = assess_replace_target(data, replace)
    if not assessment["ok"] and not force:
        reasons = "; ".join(assessment["reasons"]) or "unknown"
        safe = list_safe_replace_targets(data)
        raise ValueError(
            f"{replace!r} is not a verified groove slot ({reasons}). "
            f"Use one of {safe} or pass force=True"
        )

    if not stock_blob.data:
        raise ValueError(f"could not map event blob for {replace!r}")
    slot_raw = data[stock_blob.slot_offset : stock_blob.slot_end]
    if b"instance" in slot_raw or (b"{" in slot_raw and b"}" in slot_raw):
        raise ValueError(
            f"{replace!r} event slot contains ASCII/template data; "
            f"refusing even with force — use {list(RECOMMENDED_REPLACE)}"
        )
    head = stock_blob.data[:8]
    if head and all(32 <= b < 127 for b in head):
        raise ValueError(
            f"{replace!r} event pointer looks like ASCII ({head!r}); "
            f"refusing even with force — use {list(RECOMMENDED_REPLACE)}"
        )
    stock_decoded = decode_pattern_events(stock_blob.data, strict=False)
    encoded = encode_pattern_events(
        rhythm.hits,
        config1=stock_decoded.config1,
        config2=stock_decoded.config2,
        length_ticks=rhythm.length_ticks,
    )

    decoded_self = decode_pattern_events(encoded, strict=True)
    if decoded_self.length_ticks != rhythm.length_ticks:
        raise ValueError(
            f"encoder produced {decoded_self.length_ticks} ticks, "
            f"expected {rhythm.length_ticks}"
        )

    if len(encoded) > slot_payload_capacity(data, replace):
        capacity = slot_payload_capacity(data, replace)
        raise ValueError(
            f"encoded rhythm is {len(encoded)} bytes but {replace!r} only has "
            f"{capacity} bytes free — pick a larger --replace pattern"
        )

    slot_start = stock_blob.slot_offset
    slot_end = stock_blob.slot_end
    pay_rel = stock_blob.payload_offset - slot_start
    slot_tail = bytes(data[slot_end - 2 : slot_end])
    region_len = slot_end - slot_start
    pattern_end_rel = pay_rel + len(stock_blob.data)
    has_slot_tail = _slot_has_tail(data, stock_blob)

    rows = sorted(
        ((pointer_to_offset(h.pointer_u24, data=data), h) for h in headers),
        key=lambda t: t[0],
    )
    target_fo = pointer_to_offset(target.pointer_u24, data=data)
    neighbor_name: str | None = None
    neighbor_fo: int | None = None
    for fo, h in rows:
        if fo > target_fo:
            neighbor_fo = fo
            neighbor_name = h.name
            break

    region = bytearray(data[slot_start:slot_end])
    payload = bytearray(region[pay_rel:])
    pattern_len = len(stock_blob.data)
    if len(encoded) > pattern_len:
        raise ValueError(
            f"encoded rhythm is {len(encoded)} bytes but {replace!r} pattern region "
            f"only has {pattern_len} bytes — pick a larger --replace pattern or "
            f"use --no-ambients"
        )

    payload[: len(encoded)] = encoded
    pad_start = len(encoded)
    pad_end = pattern_len
    if pad_start < pad_end:
        payload[pad_start:pad_end] = b"\x00" * (pad_end - pad_start)
    # Preserve shared slot tail (JazzFunk-style lookup tables, etc.).
    if pattern_len < len(payload):
        payload[pattern_len:] = region[pay_rel + pattern_len :]
    region[pay_rel:] = payload
    buf[slot_start:slot_end] = region

    new_header = rebuild_header(
        name=rhythm.name,
        samples=rhythm.kit,
        time_num=rhythm.time_num,
        time_den=rhythm.time_den,
        bars=rhythm.bars,
        pointer_bytes=target.pointer_bytes,
        terminator=target.terminator,
    )
    assert len(new_header) == HEADER_SIZE
    buf[target.offset : target.offset + HEADER_SIZE] = new_header

    if has_slot_tail and bytes(buf[slot_end - 2 : slot_end]) != slot_tail:
        raise RuntimeError(
            f"inject corrupted slot tail marker for {replace!r} at {slot_end - 2}"
        )
    if neighbor_fo is not None and bytes(buf[neighbor_fo : neighbor_fo + 2]) != bytes(
        data[neighbor_fo : neighbor_fo + 2]
    ):
        raise RuntimeError(
            f"inject corrupted neighbor {neighbor_name!r} prefix at {neighbor_fo}"
        )

    report: dict[str, Any] = {
        "replaced": replace,
        "replace_assessment": assessment,
        "name": rhythm.name,
        "time_sig": f"{rhythm.time_num}/{rhythm.time_den}",
        "bars": rhythm.bars,
        "header_offset": target.offset,
        "slot_offset": slot_start,
        "slot_end": slot_end,
        "payload_offset": stock_blob.payload_offset,
        "event_offset": stock_blob.file_offset,
        "payload_capacity": slot_payload_capacity(data, replace),
        "stock_event_len": pattern_len,
        "slot_tail_bytes_preserved": max(0, len(payload) - pattern_len),
        "encoded_len": len(encoded),
        "config": [stock_decoded.config1, stock_decoded.config2],
        "tail_wiped_bytes": max(0, pad_end - pad_start) if pad_start < pad_end else 0,
        "encoded_hex": encoded.hex(),
        "kit": rhythm.kit,
        "hits": len(rhythm.hits),
        "length_ticks": rhythm.length_ticks,
        "pointer_unchanged": target.pointer_hex,
        "neighbor": neighbor_name,
        "slot_tail_preserved": has_slot_tail,
        "forced": force and not assessment["ok"],
    }
    return bytes(buf), report


def create_from_gp(
    gp_path: Path,
    *,
    bar: int = 7,
    bar_end: int | None = None,
    name: str = "Balatro7",
    replace: str = "HipHop",
    src_129: Path,
    dst_129: Path,
    json_out: Path | None = None,
    track: str | None = None,
    ambients: bool = True,
    force: bool = False,
    auto_replace: bool = True,
    samples_136: Path | None = None,
) -> dict[str, Any]:
    data = src_129.read_bytes()
    ambients_note: str | None = None
    if bar_end is not None:
        if bar_end < bar:
            raise ValueError("--bar-end must be >= --bar")
        bar_numbers = list(range(bar, bar_end + 1))
        gp_bars = extract_drum_bars(gp_path, bar_numbers, track_name=track)
        rhythm = rhythm_from_gp_bars(
            gp_bars,
            name=name,
            ambients=ambients,
            crash_only_first_bar=True,
        )
        bar_meta: dict[str, Any] = {"bar_range": [bar, bar_end], "bars": bar_numbers}
        if ambients:
            try:
                pick_replace_slot(data, len(rhythm.encode()), prefer=replace)
            except ValueError:
                rhythm = rhythm_from_gp_bars(
                    gp_bars,
                    name=name,
                    ambients=False,
                    crash_only_first_bar=True,
                )
                ambients = False
                ambients_note = (
                    "Multi-bar cycle exceeds groove slot capacity with ambients; "
                    "auto-disabled ambient layers"
                )
        else:
            ambients_note = None
    else:
        gp_bar = extract_drum_bar(gp_path, bar_number=bar, track_name=track)
        rhythm = rhythm_from_gp_bar(gp_bar, name=name, ambients=ambients)
        bar_meta = {"bar": bar}
        ambients_note = None

    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(rhythm.to_dict(), indent=2) + "\n")

    bank_names: set[str] | None = None
    if samples_136 is not None and samples_136.is_file():
        from zoom_rhythm.samples import list_sample_names

        bank_names = set(list_sample_names(samples_136.read_bytes()))

    data = src_129.read_bytes()
    encoded_len = len(rhythm.encode())
    replace_used = replace
    replace_note: str | None = None
    if auto_replace and slot_payload_capacity(data, replace) < encoded_len:
        replace_used = pick_replace_slot(data, encoded_len, prefer=replace)
        replace_note = (
            f"{replace!r} only has {slot_payload_capacity(data, replace)} bytes; "
            f"using {replace_used!r} ({slot_payload_capacity(data, replace_used)} bytes)"
        )

    patched, report = inject_custom_rhythm(
        data,
        rhythm,
        replace=replace_used,
        force=force,
        sample_bank_names=bank_names,
    )
    dst_129.parent.mkdir(parents=True, exist_ok=True)
    dst_129.write_bytes(patched)
    report["source_129"] = str(src_129)
    report["output_129"] = str(dst_129)
    report["gp"] = str(gp_path)
    report.update(bar_meta)
    report["ambients"] = ambients
    report["replace_requested"] = replace
    report["replace_used"] = replace_used
    if replace_note:
        report["replace_note"] = replace_note
    if ambients_note:
        report["ambients_note"] = ambients_note
    report["bytes_changed"] = sum(1 for a, b in zip(data, patched) if a != b)
    if json_out is not None:
        report["rhythm_json"] = str(json_out)
    return report
