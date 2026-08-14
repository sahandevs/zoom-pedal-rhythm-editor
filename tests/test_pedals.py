"""Tests for Four-series pedal registry and detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.pedals import (
    FOUR_PEDAL_MODELS,
    detect_pedal_model,
    pedal_by_id,
    validate_four_firmware,
)


def test_all_four_models_registered() -> None:
    ids = {m.id for m in FOUR_PEDAL_MODELS}
    assert ids == {"g1-four", "g1x-four", "b1-four", "b1x-four"}


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("G1_FOUR_v2.00_Win_E.zip", "g1-four"),
        ("G1X_FOUR_v2.00_Win_E/Updater.exe", "g1x-four"),
        ("B1_FOUR_v2.00_Win_E.zip", "b1-four"),
        ("B1X_FOUR_v2.00_Win_E/Updater.exe", "b1x-four"),
    ],
)
def test_detect_pedal_from_path(filename: str, expected: str) -> None:
    model = detect_pedal_model(Path(filename))
    assert model is not None
    assert model.id == expected


def test_pedal_by_id_unknown() -> None:
    with pytest.raises(ValueError, match="unknown pedal"):
        pedal_by_id("ms-50g")


def test_validate_four_firmware_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="BIN/129"):
        validate_four_firmware(b"not firmware", b"Kik1.raw", b"\x00" * 4096)


@pytest.mark.skipif(
    not any(Path("fw/extracted").rglob("*Updater.exe")) if Path("fw/extracted").is_dir() else True,
    reason="stock Updater.exe not present under fw/extracted",
)
def test_detect_pedal_from_stock_exe() -> None:
    from zoom_rhythm.pack import find_stock_updaters

    found = find_stock_updaters()
    assert found
    # Prefer B1X when present (original target); otherwise any extracted model.
    exe = next((u.path for u in found if u.pedal_id == "b1x-four"), found[0].path)
    model = detect_pedal_model(exe)
    assert model is not None
    if found[0].pedal_id:
        assert model.id in {u.pedal_id for u in found}
