"""Multi-model safety: never guess which pedal to flash.

Cross-flashing one Four-series model with another's firmware causes preset
errors or partial boots (zoom-zt2#18), so anything ambiguous must fail loudly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.pack import AmbiguousUpdaterError, default_stock_exe, find_stock_updaters
from zoom_rhythm.pedals import (
    detect_family_from_port_name,
    detect_pedal_from_port_name,
    detect_pedal_model,
    pedal_by_id,
)
from zoom_rhythm.safety import assess_model_match


def _make_updater(root: Path, model_name: str) -> Path:
    """Mimic Zoom's real extracted layout, which uses spaces, not underscores."""
    folder = root / "extracted" / f"{model_name}_v2.00_Win_E"
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / f"ZOOM {model_name} System v2.00 Updater.exe"
    exe.write_bytes(b"MZ")
    return exe


@pytest.mark.parametrize(
    ("model_name", "expected"),
    [
        ("B1X FOUR", "b1x-four"),
        ("B1 FOUR", "b1-four"),
        ("G1X FOUR", "g1x-four"),
        ("G1 FOUR", "g1-four"),
    ],
)
def test_detect_pedal_from_real_zoom_layout(tmp_path: Path, model_name: str, expected: str) -> None:
    exe = _make_updater(tmp_path, model_name)
    model = detect_pedal_model(exe)
    assert model is not None
    assert model.id == expected


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        ("ZOOM B1X FOUR MIDI 1", "b1x-four"),
        ("ZOOM G1 FOUR:ZOOM G1 FOUR MIDI 1 20:0", "g1-four"),
        ("Midi Through Port-0", None),
    ],
)
def test_detect_pedal_from_port_name(port: str, expected: str | None) -> None:
    model = detect_pedal_from_port_name(port)
    assert (model.id if model else None) == expected


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        ("ZOOM B Series MIDI 1", "bass"),
        ("ZOOM G Series MIDI 1", "guitar"),
        ("ZOOM B1X FOUR", "bass"),
        ("Some Other Device", None),
    ],
)
def test_detect_family_from_port_name(port: str, expected: str | None) -> None:
    assert detect_family_from_port_name(port) == expected


def test_single_model_resolves_without_pedal_arg(tmp_path: Path) -> None:
    exe = _make_updater(tmp_path, "B1X FOUR")
    assert default_stock_exe(tmp_path) == exe


def test_multiple_models_refuse_to_guess(tmp_path: Path) -> None:
    _make_updater(tmp_path, "B1X FOUR")
    _make_updater(tmp_path, "G1X FOUR")
    with pytest.raises(AmbiguousUpdaterError, match="Multiple pedal models"):
        default_stock_exe(tmp_path)


def test_multiple_models_selected_by_pedal_id(tmp_path: Path) -> None:
    b1x = _make_updater(tmp_path, "B1X FOUR")
    g1x = _make_updater(tmp_path, "G1X FOUR")
    assert default_stock_exe(tmp_path, pedal_id="b1x-four") == b1x
    assert default_stock_exe(tmp_path, pedal_id="g1x-four") == g1x


def test_requesting_absent_model_is_an_error(tmp_path: Path) -> None:
    _make_updater(tmp_path, "B1X FOUR")
    with pytest.raises(FileNotFoundError, match="No G1 Four updater"):
        default_stock_exe(tmp_path, pedal_id="g1-four")


def test_find_stock_updaters_tags_each_model(tmp_path: Path) -> None:
    _make_updater(tmp_path, "B1 FOUR")
    _make_updater(tmp_path, "G1X FOUR")
    found = find_stock_updaters(tmp_path)
    assert {u.pedal_id for u in found} == {"b1-four", "g1x-four"}


def test_model_mismatch_is_blocking() -> None:
    match = assess_model_match(
        updater_pedal=pedal_by_id("b1x-four"),
        port_name="ZOOM G1X FOUR MIDI 1",
    )
    assert match["status"] == "mismatch"


def test_cross_family_generic_port_is_blocking() -> None:
    match = assess_model_match(
        updater_pedal=pedal_by_id("b1x-four"),
        port_name="ZOOM G Series MIDI 1",
    )
    assert match["status"] == "family-mismatch"


def test_same_model_matches() -> None:
    match = assess_model_match(
        updater_pedal=pedal_by_id("b1x-four"),
        port_name="ZOOM B1X FOUR MIDI 1",
    )
    assert match["status"] == "match"


def test_update_mode_generic_name_is_not_blocking() -> None:
    """In FIRMWARE UPDATE mode the pedal reports only its series, not a model."""
    match = assess_model_match(
        updater_pedal=pedal_by_id("b1x-four"),
        port_name="ZOOM B Series MIDI 1",
    )
    assert match["status"] == "family-match"


def test_no_device_connected_is_not_blocking() -> None:
    match = assess_model_match(updater_pedal=pedal_by_id("b1x-four"), port_name=None)
    assert match["status"] == "unverified"
