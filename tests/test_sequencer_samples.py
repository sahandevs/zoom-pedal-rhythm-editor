"""Tests for step sequencer and sample replacement."""

from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest

from zoom_rhythm.pattern_codec import decode_pattern_events, expected_length_ticks
from zoom_rhythm.headers import find_header_by_name, iter_headers
from zoom_rhythm.sample_patch import (
    catalog_samples,
    load_wav_pcm,
    replace_sample,
    validate_sample_replacement,
    write_sample_bytes,
)
from zoom_rhythm.samples import parse_sample_table, read_sample_bytes
from zoom_rhythm.sequencer import StepPattern


@pytest.fixture(scope="module")
def bin136() -> bytes:
    path = Path(__file__).resolve().parents[1] / "fw" / "bin" / "136"
    if not path.is_file():
        pytest.skip("fw/bin/136 missing")
    return path.read_bytes()


def test_step_pattern_to_rhythm_7_4() -> None:
    p = StepPattern(time_num=7, time_den=4, bars=1, steps_per_beat=4)
    p.set_hit(0, 1, 13)
    p.set_hit(4, 5, 12)
    rhythm = p.to_custom_rhythm()
    assert rhythm.time_num == 7 and rhythm.time_den == 4
    assert rhythm.length_ticks == expected_length_ticks(7, 4, 1)
    enc = rhythm.encode()
    dec = decode_pattern_events(enc)
    assert dec.length_ticks == rhythm.length_ticks
    assert len(dec.hits) == 2


def test_step_pattern_steps_scale_with_time_sig() -> None:
    p = StepPattern(time_num=7, time_den=4, bars=2, steps_per_beat=4)
    assert p.steps_per_bar == 28
    assert p.steps_total == 56


def test_step_pattern_toggle() -> None:
    p = StepPattern()
    assert p.toggle_hit(0, 1) == 12
    assert p.toggle_hit(0, 1) == 15
    assert p.toggle_hit(0, 1) == 0


@pytest.fixture(scope="module")
def fw129() -> bytes:
    path = Path(__file__).resolve().parents[1] / "fw" / "bin" / "129"
    if not path.is_file():
        pytest.skip("fw/bin/129 missing")
    return path.read_bytes()


def test_step_pattern_from_firmware_hiphop(fw129: bytes) -> None:
    hip = find_header_by_name(iter_headers(fw129), "HipHop")
    p = StepPattern.from_firmware_header(fw129, hip)
    assert p is not None
    assert len(p.hits) >= 60
    assert p.kit[0] == "Kik1.raw"
    rhythm = p.to_custom_rhythm()
    assert rhythm.length_ticks == expected_length_ticks(hip.time_num, hip.time_den, hip.bars)


def test_initial_beat_pattern_loads_stock_unchanged_time_sig(fw129: bytes) -> None:
    from zoom_rhythm.gui import _initial_beat_pattern

    hip = find_header_by_name(iter_headers(fw129), "HipHop")
    pattern, hint = _initial_beat_pattern(
        name="MyEdit",
        replace_slot="HipHop",
        time_num=hip.time_num,
        time_den=hip.time_den,
        bars=hip.bars,
        source_header=hip,
        data129=fw129,
        pending_grid=None,
    )
    assert hint is not None
    assert "HipHop" in hint
    assert len(pattern.hits) >= 60
    assert pattern.name == "MyEdit"


def test_initial_beat_pattern_skips_stock_when_time_sig_changes(fw129: bytes) -> None:
    from zoom_rhythm.gui import _initial_beat_pattern

    hip = find_header_by_name(iter_headers(fw129), "HipHop")
    pattern, hint = _initial_beat_pattern(
        name="MyEdit",
        replace_slot="HipHop",
        time_num=7,
        time_den=4,
        bars=hip.bars,
        source_header=hip,
        data129=fw129,
        pending_grid=None,
    )
    assert hint is None
    assert pattern.hits == {}


def test_sample_write_roundtrip(bin136: bytes) -> None:
    data = bytearray(bin136)
    entry = next(e for e in parse_sample_table(data) if e.name == "Click.raw")
    orig = read_sample_bytes(bytes(data), entry)
    write_sample_bytes(data, entry, orig)
    again = read_sample_bytes(bytes(data), entry)
    assert again == orig


def test_validate_rejects_oversized(bin136: bytes) -> None:
    entry = next(e for e in parse_sample_table(bin136) if e.name == "Click.raw")
    report = validate_sample_replacement(entry, b"\x00" * (entry.size + 2))
    assert not report.ok
    assert report.errors


def test_replace_sample_shorter_wav(bin136: bytes, tmp_path: Path) -> None:
    entry = next(e for e in parse_sample_table(bin136) if e.name == "Click.raw")
    orig = read_sample_bytes(bin136, entry)
    short = orig[: len(orig) // 2]
    patched, report = replace_sample(bin136, "Click.raw", short)
    assert report.ok
    entry2 = next(e for e in parse_sample_table(patched) if e.name == "Click.raw")
    readback = read_sample_bytes(patched, entry2)
    assert readback[: len(short)] == short


def test_load_wav_mono(tmp_path: Path) -> None:
    wav = tmp_path / "t.wav"
    with wave.open(str(wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00\x01" * 100)
    pcm = load_wav_pcm(wav)
    assert len(pcm) == 200


def test_catalog_samples(bin136: bytes) -> None:
    cat = catalog_samples(bin136)
    assert any(s.name == "Kik1.raw" for s in cat)


def test_normalize_pcm_peak() -> None:
    import struct

    from zoom_rhythm.samples import normalize_pcm_peak

    pcm = b"".join(struct.pack("<h", 32000 if i % 2 == 0 else -30000) for i in range(100))
    out = normalize_pcm_peak(pcm, target_peak=24000)
    peak = max(abs(struct.unpack_from("<h", out, i)[0]) for i in range(0, len(out), 2))
    assert peak <= 24000
    assert peak > 20000


def test_fit_pcm_to_slot_trims_and_pads() -> None:
    from zoom_rhythm.sample_patch import fit_pcm_to_slot

    long_pcm = b"\x01\x00" * 200
    fitted, note = fit_pcm_to_slot(long_pcm, 100)
    assert len(fitted) == 100
    assert note and "Trimmed" in note

    short_pcm = b"\x02\x00" * 10
    fitted2, note2 = fit_pcm_to_slot(short_pcm, 100)
    assert len(fitted2) == 100
    assert fitted2[:20] == short_pcm


def test_import_sample_for_slot_wav(tmp_path: Path, bin136: bytes) -> None:
    import struct
    import wave

    from zoom_rhythm.sample_patch import find_sample_entry, import_sample_for_slot

    entry = next(e for e in parse_sample_table(bin136) if e.name == "Click.raw")
    slot = find_sample_entry(bin136, "Click.raw")
    wav = tmp_path / "hit.wav"
    with wave.open(str(wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"".join(struct.pack("<h", i * 40) for i in range(500)))
    pcm, report = import_sample_for_slot(slot, wav, auto_fit=True)
    assert report.ok
    assert len(pcm) == entry.size
