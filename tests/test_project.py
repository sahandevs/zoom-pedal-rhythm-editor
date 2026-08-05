"""Tests for multi-pattern project API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zoom_rhythm.headers import find_header_by_name, iter_headers
from zoom_rhythm.project import (
    PatternPatch,
    RhythmProject,
    apply_project,
    load_project,
    save_project,
    validate_project,
)


def test_project_roundtrip(tmp_path: Path) -> None:
    project = RhythmProject(
        name="Test",
        patterns=[
            PatternPatch(name="Metro7", source="metro7"),
        ],
    )
    path = tmp_path / "p.json"
    save_project(project, path)
    loaded = load_project(path)
    assert loaded.name == "Test"
    assert len(loaded.patterns) == 1
    assert loaded.patterns[0].source == "metro7"


def test_apply_metro7_only(fw: bytes, tmp_path: Path) -> None:
    stock = tmp_path / "129"
    stock.write_bytes(fw)
    out = tmp_path / "129.out"
    project = RhythmProject(
        stock_129=stock,
        output_129=out,
        output_exe=None,
        patterns=[PatternPatch(name="Metro7", source="metro7")],
    )
    result = apply_project(project, pack=False)
    assert result.bytes_changed > 0
    patched = out.read_bytes()
    headers = iter_headers(patched)
    assert "Metro7" in {h.name for h in headers}
    assert "Metro5" not in {h.name for h in headers}


def test_apply_multi_pattern_gp_and_metro7(fw: bytes, tmp_path: Path) -> None:
    gp = Path(__file__).resolve().parents[1] / "fixtures" / "balatro.gp"
    if not gp.is_file():
        pytest.skip("fixtures/balatro.gp missing")
    stock = tmp_path / "129"
    stock.write_bytes(fw)
    out = tmp_path / "129.out"
    project = RhythmProject(
        stock_129=stock,
        output_129=out,
        output_exe=None,
        patterns=[
            PatternPatch(
                name="Balatro7",
                source="gp",
                gp=gp,
                bar=7,
                replace="HipHop",
                ambients=False,
            ),
            PatternPatch(name="Metro7", source="metro7"),
        ],
    )
    errors = validate_project(project)
    assert not errors
    result = apply_project(project, pack=False)
    patched = out.read_bytes()
    headers = iter_headers(patched)
    names = {h.name for h in headers}
    assert "Balatro7" in names
    assert "Metro7" in names
    assert result.pattern_reports[0].ok
    assert result.pattern_reports[1].ok


def test_validate_duplicate_replace(fw: bytes, tmp_path: Path) -> None:
    stock = tmp_path / "129"
    stock.write_bytes(fw)
    project = RhythmProject(
        stock_129=stock,
        patterns=[
            PatternPatch(name="A", source="json", json=tmp_path / "a.json", replace="HipHop"),
            PatternPatch(name="B", source="json", json=tmp_path / "b.json", replace="HipHop"),
        ],
    )
    errors = validate_project(project)
    assert any("duplicate replace" in e for e in errors)


def test_load_example_project() -> None:
    path = Path(__file__).resolve().parents[1] / "fixtures" / "example.project.json"
    if not path.is_file():
        pytest.skip("example project missing")
    project = load_project(path)
    assert len(project.patterns) == 2
    assert project.patterns[0].name == "Balatro7"
