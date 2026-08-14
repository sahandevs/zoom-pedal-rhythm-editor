"""Tests for BIN/139 boot version label patching."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoom_rhythm.boot import (
    VERSION_OFFSET,
    VERSION_LEN,
    patch_boot_version,
    read_boot_version,
    verify_boot_139,
)

ROOT = Path(__file__).resolve().parents[1]


def _resolve_boot_139() -> Path | None:
    from zoom_rhythm.boot import default_boot_139

    try:
        return default_boot_139(ROOT / "fw")
    except FileNotFoundError:
        return None


BOOT_139 = _resolve_boot_139()


@pytest.fixture(scope="module")
def boot_blob() -> bytes:
    if BOOT_139 is None or not BOOT_139.is_file():
        pytest.skip("BIN/139 missing — run scripts/extract_129.sh")
    return BOOT_139.read_bytes()


def test_stock_version_field(boot_blob: bytes) -> None:
    assert read_boot_version(boot_blob) == "2.00"
    check = verify_boot_139(boot_blob)
    assert check.ok is True
    assert check.stock is True
    assert check.warnings == []


def test_custom_boot_label_allowed(boot_blob: bytes) -> None:
    patched, report = patch_boot_version(boot_blob, "SHND")
    assert len(patched) == len(boot_blob)
    assert patched[VERSION_OFFSET : VERSION_OFFSET + VERSION_LEN] == b"SHND"
    check = verify_boot_139(patched)
    assert check.ok is True
    assert check.warnings


def test_editor_boot_label_zpre(boot_blob: bytes) -> None:
    from zoom_rhythm.boot import EDITOR_BOOT_LABEL, make_editor_boot

    patched = make_editor_boot(boot_blob)
    assert read_boot_version(patched) == EDITOR_BOOT_LABEL


def test_patch_boot_version_rejects_wrong_length(boot_blob: bytes) -> None:
    with pytest.raises(ValueError, match="exactly 4"):
        patch_boot_version(boot_blob, "BALATRO")
