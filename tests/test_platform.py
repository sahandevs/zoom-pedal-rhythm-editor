"""Tests for cross-platform helpers."""

from __future__ import annotations

import sys

from zoom_rhythm import platform_util as pu


def test_flash_backend_matches_platform() -> None:
    if sys.platform == "win32":
        assert pu.flash_backend() == "native"
        assert not pu.needs_wine_bridge()
    else:
        assert pu.flash_backend() == "wine"


def test_user_data_dir_exists() -> None:
    path = pu.user_data_dir()
    assert path.is_dir()
