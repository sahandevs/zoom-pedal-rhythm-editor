"""Tests for zoom-rhythm (uses extracted fw/bin/129 when present)."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.events import (
    DRUM_DATA_OFFSET_V200,
    compute_load_base,
    extract_event_blob,
    find_metro_click_pattern,
    pointer_to_offset,
    synthesize_metro_clicks,
)
from zoom_rhythm.headers import (
    DEFAULT_HEADER_OFFSET_V200,
    HEADER_SIZE,
    find_header_by_name,
    iter_headers,
    parse_header,
    rebuild_header,
)
from zoom_rhythm.patch import patch_metro5_to_metro7

FW_129 = Path(__file__).resolve().parents[1] / "fw" / "bin" / "129"
HAS_FW = FW_129.is_file()


@pytest.fixture(scope="module")
def fw() -> bytes:
    if not HAS_FW:
        pytest.skip("fw/bin/129 not extracted; run scripts/fetch_fw.sh && scripts/extract_129.sh")
    return FW_129.read_bytes()


def test_header_size_constant() -> None:
    assert HEADER_SIZE == 124


def test_rebuild_roundtrip_synthetic() -> None:
    raw = rebuild_header(
        name="Metro7",
        samples=["Click.raw"] + [""] * 8,
        time_num=7,
        time_den=4,
        bars=1,
        pointer_bytes=bytes.fromhex("c81118"),
    )
    hdr = parse_header(raw, 0, 0)
    assert hdr.name == "Metro7"
    assert hdr.time_num == 7
    assert hdr.time_den == 4
    assert hdr.bars == 1
    assert hdr.pointer_bytes == bytes.fromhex("c81118")
    assert hdr.terminator == 0xC0


def test_synth_metro_7_fits_stock_region() -> None:
    stock_len = len(bytes.fromhex("0019005f0c190c190c190c19005f0c190c190c190cf0"))
    synth = synthesize_metro_clicks(7, bars=1)
    assert len(synth) <= stock_len
    assert synth.endswith(b"\xf0")


def test_dump_headers_metro_family(fw: bytes) -> None:
    headers = iter_headers(fw)
    assert headers[0].offset == DEFAULT_HEADER_OFFSET_V200
    by_name = {h.name: h for h in headers}
    assert by_name["Metro3"].time_sig == "3/4"
    assert by_name["Metro4"].time_sig == "4/4"
    assert by_name["Metro5"].time_sig == "5/4"
    assert by_name["5/4 Grv"].time_sig == "5/4"
    assert by_name["Waltz"].time_sig == "3/4"


def test_hiphop_event_blob_looks_like_tracker(fw: bytes) -> None:
    hip = find_header_by_name(iter_headers(fw), "HipHop")
    blob = extract_event_blob(fw, hip)
    assert blob.slot_offset == pointer_to_offset(hip.pointer_u24, data=fw)
    assert blob.slot_end - blob.slot_offset == 144
    assert blob.looks_like_tracker
    assert blob.data.endswith(b"\xf0")
    assert len(blob.data) > 16


def test_metro_click_pattern_present(fw: bytes) -> None:
    found = find_metro_click_pattern(fw)
    assert found is not None
    assert found.clicks_per_span >= 4


def test_patch_metro7_header_and_events(fw: bytes) -> None:
    patched, report = patch_metro5_to_metro7(fw, patch_events=True)
    headers = iter_headers(patched)
    names = {h.name for h in headers}
    assert "Metro7" in names
    assert "Metro5" not in names
    metro7 = find_header_by_name(headers, "Metro7")
    assert metro7.time_sig == "7/4"
    assert report["event_patch"]["status"] == "applied"
    # size preserved
    assert len(patched) == len(fw)


def test_sample_bank_loads_click_and_kick() -> None:
    path = Path(__file__).resolve().parents[1] / "fw" / "bin" / "136"
    if not path.is_file():
        pytest.skip("fw/bin/136 missing")
    from zoom_rhythm.samples import load_sample_bank

    bank = load_sample_bank(path.read_bytes())
    assert "Click.raw" in bank
    assert "Kik1.raw" in bank
    assert len(bank["Click.raw"]) > 1000
    assert len(bank["Kik1.raw"]) > 10000


def test_render_metro5_wav(fw: bytes) -> None:
    path136 = Path(__file__).resolve().parents[1] / "fw" / "bin" / "136"
    if not path136.is_file():
        pytest.skip("fw/bin/136 missing")
    from zoom_rhythm.render import render_pattern
    from zoom_rhythm.samples import load_sample_bank

    bank = load_sample_bank(path136.read_bytes())
    header = find_header_by_name(iter_headers(fw), "Metro5")
    pcm, hits = render_pattern(header, fw, bank, bpm=120)
    assert len(hits) == 10  # 5/4 * 2 bars
    assert all("Click" in h.sample for h in hits)
    assert len(pcm) > 44100  # >1s


def test_render_guide_uses_clicks(fw: bytes) -> None:
    path136 = Path(__file__).resolve().parents[1] / "fw" / "bin" / "136"
    if not path136.is_file():
        pytest.skip("fw/bin/136 missing")
    from zoom_rhythm.render import render_pattern
    from zoom_rhythm.samples import load_sample_bank

    bank = load_sample_bank(path136.read_bytes())
    header = find_header_by_name(iter_headers(fw), "GUIDE")
    _pcm, hits = render_pattern(header, fw, bank, bpm=120)
    assert len(hits) == 8  # 4/4 * 2 bars
    assert all(h.sample == "Click.raw" for h in hits)
    assert hits[0].tick == 0 and hits[1].tick == 12


def test_pack_dry_run_metro7() -> None:
    root = Path(__file__).resolve().parents[1]
    exe = root / "fw" / "extracted"
    matches = list(exe.rglob("*Updater.exe")) if exe.is_dir() else []
    rhythm = root / "out" / "129.metro7"
    if not matches or not rhythm.is_file():
        pytest.skip("updater exe or patched 129 missing")
    from zoom_rhythm.pack import pack_updater

    report = pack_updater(
        matches[0],
        root / "out" / "updater_dry.exe",
        {"129": rhythm},
        dry_run=True,
    )
    assert report.replacements[0]["size"] == rhythm.stat().st_size
    assert report.bytes_changed > 0


def test_pattern_codec_roundtrip_ticks() -> None:
    from zoom_rhythm.pattern_codec import PatternHit, decode_pattern_events, encode_pattern_events

    hits = [
        PatternHit(0, 1, 13),
        PatternHit(0, 5, 10),
        PatternHit(12, 3, 12),
        PatternHit(24, 1, 8),
    ]
    blob = encode_pattern_events(hits, length_ticks=48)
    decoded = decode_pattern_events(blob)
    assert decoded.length_ticks == 48
    assert [(h.tick, h.sample, h.volume) for h in decoded.hits] == [
        (0, 1, 13),
        (0, 5, 10),
        (12, 3, 12),
        (24, 1, 8),
    ]


def test_hiphop_decodes_to_96_ticks(fw: bytes) -> None:
    from zoom_rhythm.pattern_codec import decode_pattern_events

    hip = find_header_by_name(iter_headers(fw), "HipHop")
    blob = extract_event_blob(fw, hip)
    decoded = decode_pattern_events(blob.data)
    assert decoded.length_ticks == 96
    assert len(decoded.hits) >= 40


def test_import_balatro_bar7() -> None:
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.custom import rhythm_from_gp_bar
    from zoom_rhythm.gpif import extract_drum_bar

    bar = extract_drum_bar(gp, bar_number=7)
    assert bar.time_num == 7
    assert bar.time_den == 4
    assert bar.length_ticks == 84
    assert any(h.midi == 36 for h in bar.hits)  # kick
    assert any(h.midi == 42 for h in bar.hits)  # hh
    rhythm = rhythm_from_gp_bar(bar, name="Balatro7")
    enc = rhythm.encode()
    assert enc.endswith(b"\xf0")
    assert len(enc) < 120


def test_inject_balatro_into_hiphop(fw: bytes) -> None:
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.custom import inject_custom_rhythm, rhythm_from_gp_bar
    from zoom_rhythm.gpif import extract_drum_bar
    from zoom_rhythm.pattern_codec import decode_pattern_events

    rhythm = rhythm_from_gp_bar(extract_drum_bar(gp, 7), name="Balatro7")
    patched, report = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    assert len(patched) == len(fw)
    hdr = find_header_by_name(iter_headers(patched), "Balatro7")
    assert hdr.time_sig == "7/4"
    assert hdr.bars == 1
    blob = extract_event_blob(patched, hdr)
    decoded = decode_pattern_events(blob.data)
    assert decoded.length_ticks == 84
    assert report["encoded_len"] <= report["stock_event_len"]


def test_inject_preserves_next_pattern_marker(fw: bytes) -> None:
    """JazzFunk prefix after HipHop slot must survive inject."""
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    from zoom_rhythm.custom import inject_custom_rhythm, rhythm_from_gp_bar
    from zoom_rhythm.gpif import extract_drum_bar

    hip = find_header_by_name(iter_headers(fw), "HipHop")
    stock_blob = extract_event_blob(fw, hip)
    jazz_prefix = fw[stock_blob.slot_end : stock_blob.slot_end + 4]

    rhythm = rhythm_from_gp_bar(extract_drum_bar(gp, 7), name="Balatro7")
    patched, _ = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    assert patched[stock_blob.slot_end : stock_blob.slot_end + 4] == jazz_prefix


def test_flash_plan_dry_run() -> None:
    root = Path(__file__).resolve().parents[1]
    rhythm = root / "out" / "129.metro7"
    if not rhythm.is_file():
        pytest.skip("patched 129 missing")
    from zoom_rhythm.flash import build_flash_plan

    plan = build_flash_plan(
        action="flash",
        rhythm_blob=rhythm,
        dry_run=True,
        use_bridge=True,
    )
    assert plan.checks["rhythm_blob_exists"] is True
    assert plan.use_bridge is True
    assert any("FIRMWARE UPDATE" in s for s in plan.steps)
    assert any("Bridge" in s or "bridge" in s for s in plan.steps)
