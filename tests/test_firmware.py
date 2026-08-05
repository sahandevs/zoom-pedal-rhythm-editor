"""Tests for firmware extraction from updater EXE."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.firmware import extract_bins_from_exe, load_firmware

_STOCK_EXE = Path("fw/B1X_FOUR_v2.00_Win_E/Updater.exe")


@pytest.mark.skipif(not _STOCK_EXE.is_file(), reason="stock Updater.exe not present")
def test_extract_bins_from_exe() -> None:
    b129, b136, b139 = extract_bins_from_exe(_STOCK_EXE)
    assert len(b129) > 400_000
    assert len(b136) > 100_000
    assert len(b139) >= 4096
    assert b"Metro5" in b129 or b"8Beats1" in b129
    assert b"Kik1.raw" in b136


def test_load_firmware_rejects_missing() -> None:
    with pytest.raises(FileNotFoundError):
        load_firmware(Path("/nonexistent/updater.exe"))
