"""In-depth tests for custom rhythm import / inject / codec."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.custom import (
    RECOMMENDED_REPLACE,
    assess_replace_target,
    inject_custom_rhythm,
    list_safe_replace_targets,
    pick_replace_slot,
    rhythm_from_gp_bar,
    rhythm_from_gp_bars,
    slot_payload_capacity,
)
from zoom_rhythm.events import extract_event_blob, pointer_to_offset
from zoom_rhythm.gpif import extract_drum_bar
from zoom_rhythm.headers import find_header_by_name, iter_headers
from zoom_rhythm.pattern_codec import (
    PatternHit,
    decode_pattern_events,
    encode_pattern_events,
    expected_length_ticks,
)

ROOT = Path(__file__).resolve().parents[1]
FW_129 = ROOT / "fw" / "bin" / "129"
FW_136 = ROOT / "fw" / "bin" / "136"
GP = ROOT / "fixtures" / "balatro.gp"
HAS_FW = FW_129.is_file()
HAS_GP = GP.is_file()


@pytest.fixture(scope="module")
def fw() -> bytes:
    if not HAS_FW:
        pytest.skip("fw/bin/129 missing")
    return FW_129.read_bytes()


@pytest.fixture(scope="module")
def gp_bar():
    if not HAS_GP:
        pytest.skip("fixtures/balatro.gp missing")
    return extract_drum_bar(GP, 7)


def test_mungewell_hiphop_roundtrip_length(fw: bytes) -> None:
    """HipHop is the community golden pattern (issue #17 / decode_patterns)."""
    hip = find_header_by_name(iter_headers(fw), "HipHop")
    blob = extract_event_blob(fw, hip)
    decoded = decode_pattern_events(blob.data, strict=False)
    assert decoded.length_ticks == 96
    assert len(decoded.hits) >= 68
    enc = encode_pattern_events(
        decoded.hits,
        config1=decoded.config1,
        config2=decoded.config2,
        length_ticks=decoded.length_ticks,
    )
    again = decode_pattern_events(enc, strict=True)
    assert again.length_ticks == 96


def test_only_recommended_slots_are_strict_safe(fw: bytes) -> None:
    safe = list_safe_replace_targets(fw)
    assert "HipHop" in safe
    assert "Fusion" in safe
    # ASCII / code pointers must never be considered safe.
    for bad in ("5/4 Grv", "Punk", "Jazz1"):
        assert bad not in safe
        a = assess_replace_target(fw, bad)
        assert a["ok"] is False
    for name in RECOMMENDED_REPLACE:
        assert assess_replace_target(fw, name)["ok"] is True


def test_reject_unsafe_replace_without_force(fw: bytes, gp_bar) -> None:
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=False)
    with pytest.raises(ValueError, match="not a verified groove slot"):
        inject_custom_rhythm(fw, rhythm, replace="Metro4", force=False)


def test_force_allows_large_unsafe_slot(fw: bytes, gp_bar) -> None:
    """Metro4 is large enough but fails tick match — force overrides."""
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=False)
    patched, report = inject_custom_rhythm(
        fw, rhythm, replace="Metro4", force=True
    )
    assert report["forced"] is True
    assert find_header_by_name(iter_headers(patched), "Balatro7").time_sig == "7/4"


def test_inject_rejects_ascii_slot(fw: bytes, gp_bar) -> None:
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=False)
    with pytest.raises(ValueError):
        inject_custom_rhythm(fw, rhythm, replace="5/4 Grv", force=True)


def test_neighbor_marker_preserved_for_hiphop(fw: bytes, gp_bar) -> None:
    headers = iter_headers(fw)
    hip = find_header_by_name(headers, "HipHop")
    stock_blob = extract_event_blob(fw, hip)
    jazz_prefix = fw[stock_blob.slot_end : stock_blob.slot_end + 4]

    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    patched, report = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    assert patched[stock_blob.slot_end : stock_blob.slot_end + 4] == jazz_prefix
    assert report["slot_tail_preserved"] is False
    assert report["config"] == [0, 29]


def test_inject_wipes_leftover_stock_events(fw: bytes, gp_bar) -> None:
    """Shorter custom blob must not leave old HipHop pairs after the new F0."""
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    patched, report = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    hip_stock = extract_event_blob(fw, find_header_by_name(iter_headers(fw), "HipHop"))
    pay = hip_stock.payload_offset
    enc_len = report["encoded_len"]
    tail = patched[pay + enc_len : hip_stock.slot_end]
    stock_tail = fw[pay + enc_len : hip_stock.slot_end]
    assert tail != stock_tail
    assert all(b == 0x00 for b in tail)


def test_ambients_layer_kick_hh_snare(gp_bar) -> None:
    plain = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=False)
    layered = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    assert len(layered.hits) > len(plain.hits)
    # Kick (slot 1) should gain KikAmb (slot 8) at tick 0.
    assert any(h.tick == 0 and h.sample == 1 for h in layered.hits)
    assert any(h.tick == 0 and h.sample == 8 for h in layered.hits)
    # HHC (5) gains HHCAmb (7).
    assert any(h.sample == 5 for h in layered.hits)
    assert any(h.sample == 7 for h in layered.hits)


def test_four_bar_balatro_cycle(fw: bytes, gp_bar) -> None:
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.gpif import extract_drum_bars

    bars = extract_drum_bars(gp, [7, 8, 9, 10])
    rhythm = rhythm_from_gp_bars(bars, name="Balatro7", ambients=False)
    assert rhythm.bars == 4
    assert rhythm.source["cycle_bars"] == 4
    assert rhythm.length_ticks == 336
    crashes = [h for h in rhythm.hits if h.sample == 6 and h.tick % 84 == 0]
    assert len(crashes) == 1
    assert crashes[0].tick == 0
    assert crashes[0].volume == 15
    for bar_i in range(4):
        base = bar_i * 84
        end_kicks = [h for h in rhythm.hits if h.sample == 1 and h.tick == base + 72]
        assert len(end_kicks) == 1, f"bar {bar_i + 7} missing kick on beat 6"
    enc = rhythm.encode()
    assert len(enc) <= slot_payload_capacity(fw, "Samba1")


def test_auto_replace_picks_samba1_for_four_bars(fw: bytes) -> None:
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.gpif import extract_drum_bars

    bars = extract_drum_bars(gp, [7, 8, 9, 10])
    rhythm = rhythm_from_gp_bars(bars, name="Balatro7", ambients=False)
    picked = pick_replace_slot(fw, len(rhythm.encode()), prefer="HipHop")
    assert picked == "Samba1"


def test_inject_preserves_jazzfunk_shared_slot_tail(fw: bytes, gp_bar) -> None:
    """Injecting elsewhere must not wipe JazzFunk's 288 B shared tail tables."""
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.gpif import extract_drum_bars

    bars = extract_drum_bars(gp, [7, 8, 9, 10])
    rhythm = rhythm_from_gp_bars(bars, name="Balatro7", ambients=False)
    patched, _ = inject_custom_rhythm(fw, rhythm, replace="Samba1")
    jf = find_header_by_name(iter_headers(fw), "JazzFunk")
    sb = extract_event_blob(fw, jf)
    tail_start = sb.slot_offset + (sb.payload_offset - sb.slot_offset) + len(sb.data)
    assert patched[tail_start:sb.slot_end] == fw[tail_start:sb.slot_end]


def test_encoded_fits_hiphop_and_roundtrips(fw: bytes, gp_bar) -> None:
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    enc = rhythm.encode()
    hip = find_header_by_name(iter_headers(fw), "HipHop")
    stock = extract_event_blob(fw, hip)
    assert len(enc) <= len(stock.data)
    decoded = decode_pattern_events(enc, strict=True)
    assert decoded.length_ticks == 84
    assert decoded.length_ticks == expected_length_ticks(7, 4, 1)


def test_undefined_sample_rejected(fw: bytes, gp_bar) -> None:
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=False)
    rhythm.kit[0] = "NoSuch.raw"
    with pytest.raises(ValueError, match="not present in BIN/136"):
        inject_custom_rhythm(
            fw,
            rhythm,
            replace="HipHop",
            sample_bank_names={"Kik1.raw", "Click.raw"},
        )


def test_name_too_long_rejected(gp_bar) -> None:
    with pytest.raises(ValueError, match="≤ 8"):
        rhythm_from_gp_bar(gp_bar, name="TooLongName")


def test_gp_bar_out_of_range() -> None:
    if not HAS_GP:
        pytest.skip("fixtures/balatro.gp missing")
    with pytest.raises(ValueError, match="out of range"):
        extract_drum_bar(GP, 999)


def test_skiptime_overflow_rejected() -> None:
    hits = [PatternHit(0, 1, 10), PatternHit(300, 1, 10)]
    with pytest.raises(ValueError, match="skiptime"):
        encode_pattern_events(hits, length_ticks=300)


def test_preserve_simultaneous_hit_order() -> None:
    hits = [
        PatternHit(0, 5, 10),  # HH first
        PatternHit(0, 1, 12),  # then kick
        PatternHit(12, 3, 11),
    ]
    enc = encode_pattern_events(hits, length_ticks=24)
    dec = decode_pattern_events(enc, strict=True)
    assert [(h.sample, h.volume) for h in dec.hits if h.tick == 0] == [
        (5, 10),
        (1, 12),
    ]


def test_all_kit_samples_exist_in_136(gp_bar) -> None:
    if not FW_136.is_file():
        pytest.skip("fw/bin/136 missing")
    from zoom_rhythm.samples import list_sample_names

    names = set(list_sample_names(FW_136.read_bytes()))
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    missing = [s for s in rhythm.kit if s and s not in names]
    assert missing == []


def test_pack_balatro_size_matches_stock(fw: bytes, gp_bar) -> None:
    root = ROOT
    matches = list((root / "fw" / "extracted").rglob("*Updater.exe"))
    if not matches:
        pytest.skip("updater exe missing")
    from zoom_rhythm.custom import inject_custom_rhythm
    from zoom_rhythm.pack import pack_updater

    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    patched, _ = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    out = root / "out" / "129.balatro7.test"
    out.write_bytes(patched)
    report = pack_updater(
        matches[0],
        root / "out" / "updater_balatro_dry.exe",
        {"129": out},
        dry_run=True,
    )
    assert report.replacements[0]["size"] == len(patched)
    assert report.bytes_changed > 0


def test_inject_into_both_safe_targets(fw: bytes, gp_bar) -> None:
    rhythm = rhythm_from_gp_bar(gp_bar, name="Balatro7", ambients=True)
    for slot in list_safe_replace_targets(fw):
        patched, report = inject_custom_rhythm(fw, rhythm, replace=slot)
        assert len(patched) == len(fw)
        hdr = find_header_by_name(iter_headers(patched), "Balatro7")
        assert hdr.time_num == 7 and hdr.time_den == 4 and hdr.bars == 1
        blob = extract_event_blob(patched, hdr)
        dec = decode_pattern_events(blob.data, strict=True)
        assert dec.length_ticks == 84
        assert report["replace_assessment"]["ok"] is True


def test_suggest_replace_slot_4_4(fw: bytes) -> None:
    from zoom_rhythm.custom import suggest_replace_slot

    s = suggest_replace_slot(fw, time_num=4, time_den=4, bars=2, current="GUIDE")
    assert s["suggested"] in ("HipHop", "Fusion", "Samba1", "NewWave")
    assert s["suggested"] != "GUIDE"
    assert "GUIDE" in s["message"] or "guide" in s["message"].lower() or "too small" in s["message"]


def test_suggest_replace_slot_7_4(fw: bytes) -> None:
    from zoom_rhythm.custom import suggest_replace_slot

    s = suggest_replace_slot(fw, time_num=7, time_den=4, bars=4, current="HipHop")
    assert s["suggested"] == "Samba1"
