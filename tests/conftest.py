"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def fw() -> bytes:
    path = Path(__file__).resolve().parents[1] / "fw" / "bin" / "129"
    if not path.is_file():
        pytest.skip("fw/bin/129 missing — run scripts/fetch_fw.sh && extract_129.sh")
    return path.read_bytes()
