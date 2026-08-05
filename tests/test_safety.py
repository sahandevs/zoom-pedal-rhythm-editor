"""Tests for community hazard preflight / integrity guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.custom import rhythm_from_gp_bar
from zoom_rhythm.gpif import extract_drum_bar
from zoom_rhythm.safety import (
    COMMUNITY_HAZARDS,
    preflight_create,
    preflight_flash,
    recovery_steps,
    verify_patched_129_integrity,
)

ROOT = Path(__file__).resolve().parents[1]
FW_129 = ROOT / "fw" / "bin" / "129"
FW_136 = ROOT / "fw" / "bin" / "136"
GP = ROOT / "fixtures" / "balatro.gp"


@pytest.fixture(scope="module")
def fw() -> bytes:
    if not FW_129.is_file():
        pytest.skip("fw/bin/129 missing")
    return FW_129.read_bytes()


def test_community_hazards_cover_known_ids() -> None:
    ids = {h.id for h in COMMUNITY_HAZARDS}
    assert "undefined-samples" in ids
    assert "overwrite-code-in-129" in ids
    assert "interrupted-update" in ids
    assert "wine-direct-midi-timeout" in ids
    assert any("FIRMWARE UPDATE" in s or "footswitch" in s.lower() for s in recovery_steps())


def test_preflight_blocks_missing_136(fw: bytes) -> None:
    if not GP.is_file():
        pytest.skip("balatro.gp missing")
    kit = rhythm_from_gp_bar(extract_drum_bar(GP, 7)).kit
    pf = preflight_create(
        data_129=fw,
        replace="HipHop",
        kit=kit,
        samples_136=Path("/nonexistent/136"),
    )
    assert pf.ok is False
    assert any("BIN/136" in b for b in pf.blockers)


def test_preflight_blocks_bad_sample_name(fw: bytes) -> None:
    if not FW_136.is_file():
        pytest.skip("136 missing")
    pf = preflight_create(
        data_129=fw,
        replace="HipHop",
        kit=["NoSuch.raw"] + [""] * 8,
        samples_136=FW_136,
    )
    assert pf.ok is False
    assert any("NoSuch.raw" in b for b in pf.blockers)


def test_preflight_ok_for_balatro_hiphop(fw: bytes) -> None:
    if not GP.is_file() or not FW_136.is_file():
        pytest.skip("fixtures missing")
    kit = rhythm_from_gp_bar(extract_drum_bar(GP, 7)).kit
    pf = preflight_create(
        data_129=fw,
        replace="HipHop",
        kit=kit,
        samples_136=FW_136,
    )
    assert pf.ok is True
    assert pf.blockers == []


def test_integrity_detects_size_change(fw: bytes) -> None:
    blockers = verify_patched_129_integrity(fw, fw + b"\x00")
    assert any("size changed" in b for b in blockers)


def test_integrity_detects_neighbor_marker_wipe(fw: bytes) -> None:
    from zoom_rhythm.custom import inject_custom_rhythm
    from zoom_rhythm.events import extract_event_blob
    from zoom_rhythm.headers import find_header_by_name, iter_headers

    if not GP.is_file():
        pytest.skip("balatro.gp missing")
    rhythm = rhythm_from_gp_bar(extract_drum_bar(GP, 7), ambients=False)
    patched, _ = inject_custom_rhythm(fw, rhythm, replace="HipHop")
    hip = find_header_by_name(iter_headers(fw), "HipHop")
    blob = extract_event_blob(fw, hip)
    buf = bytearray(patched)
    buf[blob.slot_end : blob.slot_end + 2] = b"\xff\xff"
    blockers = verify_patched_129_integrity(fw, bytes(buf), replaced_name="HipHop")
    assert any("Neighbor prefix" in b for b in blockers)


def test_preflight_flash_mentions_recovery() -> None:
    pf = preflight_flash(rhythm_blob=None)
    assert any("FIRMWARE UPDATE" in w or "virgin" in w.lower() for w in pf.warnings + pf.recovery_steps)
