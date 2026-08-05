"""Multi-pattern rhythm projects — apply several patches to one BIN/129."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from zoom_rhythm.custom import (
    CustomRhythm,
    inject_custom_rhythm,
    load_rhythm_json,
    pick_replace_slot,
    rhythm_from_gp_bar,
    rhythm_from_gp_bars,
    slot_payload_capacity,
)
from zoom_rhythm.gpif import extract_drum_bar, extract_drum_bars
from zoom_rhythm.pack import default_stock_exe, pack_updater
from zoom_rhythm.patch import patch_metro5_to_metro7
from zoom_rhythm.platform_util import default_fw_dir, default_out_dir

PatternSource = Literal["gp", "json", "metro7", "rhythm"]


@dataclass
class PatternPatch:
    """One rhythm slot operation inside a project."""

    name: str
    source: PatternSource = "gp"
    replace: str = "HipHop"
    gp: Path | None = None
    bar: int | None = None
    bar_end: int | None = None
    track: str | None = None
    json: Path | None = None
    ambients: bool = True
    auto_replace: bool = True
    force: bool = False
    crash_only_first_bar: bool = True
    patch_events: bool = True  # metro7 only
    header_only: bool = False  # metro7 only

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for key in ("gp", "json"):
            val = out.get(key)
            if val is not None:
                out[key] = str(val)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PatternPatch:
        gp = data.get("gp")
        js = data.get("json")
        return cls(
            name=str(data["name"]),
            source=data.get("source", "gp"),
            replace=str(data.get("replace", "HipHop")),
            gp=Path(gp) if gp else None,
            bar=data.get("bar"),
            bar_end=data.get("bar_end"),
            track=data.get("track"),
            json=Path(js) if js else None,
            ambients=bool(data.get("ambients", True)),
            auto_replace=bool(data.get("auto_replace", True)),
            force=bool(data.get("force", False)),
            crash_only_first_bar=bool(data.get("crash_only_first_bar", True)),
            patch_events=bool(data.get("patch_events", True)),
            header_only=bool(data.get("header_only", False)),
        )


@dataclass
class RhythmProject:
    """Batch patch + optional pack for multiple custom grooves."""

    name: str = "Untitled"
    version: int = 1
    stock_129: Path = field(default_factory=lambda: default_fw_dir() / "bin" / "129")
    stock_136: Path | None = field(
        default_factory=lambda: default_fw_dir() / "bin" / "136"
    )
    stock_exe: Path | None = None
    output_129: Path = field(default_factory=lambda: default_out_dir() / "129.custom")
    output_exe: Path | None = field(
        default_factory=lambda: default_out_dir() / "updater_custom.exe"
    )
    boot_139: Path | None = None
    patterns: list[PatternPatch] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        def p(v: Path | None) -> str | None:
            return str(v) if v is not None else None

        return {
            "version": self.version,
            "name": self.name,
            "stock_129": str(self.stock_129),
            "stock_136": p(self.stock_136),
            "stock_exe": p(self.stock_exe),
            "output_129": str(self.output_129),
            "output_exe": p(self.output_exe),
            "boot_139": p(self.boot_139),
            "patterns": [p.to_dict() for p in self.patterns],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RhythmProject:
        def path_or_none(key: str) -> Path | None:
            raw = data.get(key)
            return Path(raw) if raw else None

        patterns = [PatternPatch.from_dict(p) for p in data.get("patterns", [])]
        return cls(
            name=str(data.get("name", "Untitled")),
            version=int(data.get("version", 1)),
            stock_129=Path(data.get("stock_129", default_fw_dir() / "bin" / "129")),
            stock_136=path_or_none("stock_136"),
            stock_exe=path_or_none("stock_exe"),
            output_129=Path(data.get("output_129", default_out_dir() / "129.custom")),
            output_exe=path_or_none("output_exe"),
            boot_139=path_or_none("boot_139"),
            patterns=patterns,
        )


@dataclass
class PatternApplyReport:
    name: str
    source: str
    replace: str | None
    ok: bool
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class ProjectResult:
    project: RhythmProject
    output_129: Path
    pattern_reports: list[PatternApplyReport]
    pack_report: dict[str, Any] | None = None
    bytes_changed: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project.to_dict(),
            "output_129": str(self.output_129),
            "bytes_changed": self.bytes_changed,
            "patterns": [asdict(r) for r in self.pattern_reports],
            "pack": self.pack_report,
        }


def load_project(path: Path) -> RhythmProject:
    data = json.loads(path.read_text())
    return RhythmProject.from_dict(data)


def save_project(project: RhythmProject, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(project.to_dict(), indent=2) + "\n")


def validate_project(project: RhythmProject) -> list[str]:
    """Return human-readable validation errors (empty if OK)."""
    errors: list[str] = []
    if not project.patterns:
        errors.append("project has no patterns")
    if not project.stock_129.is_file():
        errors.append(f"missing stock BIN/129: {project.stock_129}")

    names: set[str] = set()
    slots: set[str] = set()
    for i, spec in enumerate(project.patterns):
        if spec.name in names:
            errors.append(f"duplicate pattern name: {spec.name!r}")
        names.add(spec.name)

        if spec.source == "metro7":
            continue

        if spec.replace in slots:
            errors.append(
                f"duplicate replace slot {spec.replace!r} (pattern {spec.name!r})"
            )
        slots.add(spec.replace)

        if spec.source in ("gp", "json") and spec.source == "gp" and spec.gp is None:
            errors.append(f"pattern {spec.name!r}: gp source requires gp path")
        if spec.source == "json" and spec.json is None:
            errors.append(f"pattern {spec.name!r}: json source requires json path")
        if spec.source == "gp" and spec.gp is not None and not spec.gp.is_file():
            errors.append(f"pattern {spec.name!r}: GP file not found: {spec.gp}")
        if spec.source == "json" and spec.json is not None and not spec.json.is_file():
            errors.append(f"pattern {spec.name!r}: JSON not found: {spec.json}")

    if project.boot_139 is not None and not project.boot_139.is_file():
        errors.append(f"missing boot BIN/139: {project.boot_139}")

    if project.output_exe is not None:
        stock_exe = project.stock_exe or _resolve_stock_exe(project)
        try:
            exists = stock_exe.is_file()
        except OSError:
            exists = False
        if not exists:
            errors.append(f"missing stock updater: {stock_exe}")

    return errors


def _resolve_stock_exe(project: RhythmProject) -> Path:
    if project.stock_exe is not None:
        return project.stock_exe
    return default_stock_exe(default_fw_dir())


def _sample_bank(project: RhythmProject) -> set[str] | None:
    if project.stock_136 is None or not project.stock_136.is_file():
        return None
    from zoom_rhythm.samples import list_sample_names

    return set(list_sample_names(project.stock_136.read_bytes()))


def build_rhythm(spec: PatternPatch, data_129: bytes) -> tuple[CustomRhythm, str, dict[str, Any]]:
    """Resolve a patch spec to a ``CustomRhythm`` and chosen replace slot."""
    meta: dict[str, Any] = {}
    if spec.source in ("json", "rhythm"):
        if spec.json is None:
            raise ValueError(f"{spec.name}: json path required")
        rhythm = load_rhythm_json(spec.json)
        if rhythm.name != spec.name:
            meta["name_override"] = rhythm.name
        rhythm.name = spec.name
        replace = spec.replace
    elif spec.source == "gp":
        if spec.gp is None:
            raise ValueError(f"{spec.name}: gp path required")
        ambients = spec.ambients
        if spec.bar_end is not None:
            if spec.bar is None:
                raise ValueError(f"{spec.name}: bar required with bar_end")
            bar_numbers = list(range(spec.bar, spec.bar_end + 1))
            gp_bars = extract_drum_bars(spec.gp, bar_numbers, track_name=spec.track)
            rhythm = rhythm_from_gp_bars(
                gp_bars,
                name=spec.name,
                ambients=ambients,
                crash_only_first_bar=spec.crash_only_first_bar,
            )
            meta["bar_range"] = [spec.bar, spec.bar_end]
            if ambients:
                try:
                    pick_replace_slot(data_129, len(rhythm.encode()), prefer=spec.replace)
                except ValueError:
                    rhythm = rhythm_from_gp_bars(
                        gp_bars,
                        name=spec.name,
                        ambients=False,
                        crash_only_first_bar=spec.crash_only_first_bar,
                    )
                    meta["ambients"] = False
                    meta["ambients_note"] = "auto-disabled (slot too small)"
        else:
            bar_num = spec.bar if spec.bar is not None else 7
            gp_bar = extract_drum_bar(spec.gp, bar_num, track_name=spec.track)
            rhythm = rhythm_from_gp_bar(gp_bar, name=spec.name, ambients=ambients)
            meta["bar"] = bar_num
        replace = spec.replace
        if spec.auto_replace and slot_payload_capacity(data_129, replace) < len(
            rhythm.encode()
        ):
            replace = pick_replace_slot(data_129, len(rhythm.encode()), prefer=spec.replace)
            meta["auto_replace"] = {
                "from": spec.replace,
                "to": replace,
                "capacity": slot_payload_capacity(data_129, replace),
            }
        return rhythm, replace, meta
    else:
        raise ValueError(f"{spec.name}: unsupported build source {spec.source!r}")

    if spec.auto_replace and slot_payload_capacity(data_129, replace) < len(
        rhythm.encode()
    ):
        replace = pick_replace_slot(data_129, len(rhythm.encode()), prefer=spec.replace)
        meta["auto_replace"] = {
            "from": spec.replace,
            "to": replace,
            "capacity": slot_payload_capacity(data_129, replace),
        }
    return rhythm, replace, meta


def apply_pattern(
    data: bytes,
    spec: PatternPatch,
    *,
    sample_bank: set[str] | None = None,
) -> tuple[bytes, PatternApplyReport]:
    if spec.source == "metro7":
        try:
            patched, report = patch_metro5_to_metro7(
                data,
                patch_events=spec.patch_events and not spec.header_only,
            )
        except Exception as exc:  # noqa: BLE001
            return data, PatternApplyReport(
                name=spec.name,
                source=spec.source,
                replace=None,
                ok=False,
                error=str(exc),
            )
        return patched, PatternApplyReport(
            name="Metro7",
            source=spec.source,
            replace="Metro5",
            ok=True,
            detail=report,
        )

    try:
        rhythm, replace, meta = build_rhythm(spec, data)
        patched, inject_report = inject_custom_rhythm(
            data,
            rhythm,
            replace=replace,
            force=spec.force,
            sample_bank_names=sample_bank,
        )
    except Exception as exc:  # noqa: BLE001
        return data, PatternApplyReport(
            name=spec.name,
            source=spec.source,
            replace=spec.replace,
            ok=False,
            error=str(exc),
        )

    detail = dict(inject_report)
    detail.update(meta)
    return patched, PatternApplyReport(
        name=spec.name,
        source=spec.source,
        replace=replace,
        ok=True,
        detail=detail,
    )


def apply_project(
    project: RhythmProject,
    *,
    dry_run: bool = False,
    pack: bool = True,
) -> ProjectResult:
    """Apply all pattern patches sequentially, then optionally pack the updater."""
    errors = validate_project(project)
    if errors:
        raise ValueError("project validation failed:\n  - " + "\n  - ".join(errors))

    data = project.stock_129.read_bytes()
    bank = _sample_bank(project)
    reports: list[PatternApplyReport] = []

    for spec in project.patterns:
        data, report = apply_pattern(data, spec, sample_bank=bank)
        reports.append(report)
        if not report.ok:
            raise RuntimeError(
                f"pattern {spec.name!r} failed: {report.error}"
            )

    stock_size = len(project.stock_129.read_bytes())
    if len(data) != stock_size:
        raise RuntimeError(f"BIN/129 size changed ({len(data)} != {stock_size})")

    bytes_changed = sum(a != b for a, b in zip(project.stock_129.read_bytes(), data))

    if not dry_run:
        project.output_129.parent.mkdir(parents=True, exist_ok=True)
        project.output_129.write_bytes(data)

    pack_report: dict[str, Any] | None = None
    if pack and project.output_exe is not None:
        stock_exe = _resolve_stock_exe(project)
        replacements: dict[str, Path] = {"129": project.output_129}
        if project.boot_139 is not None:
            replacements["139"] = project.boot_139
        pack_report = pack_updater(
            stock_exe,
            project.output_exe,
            replacements,
            dry_run=dry_run,
        ).to_dict()

    return ProjectResult(
        project=project,
        output_129=project.output_129,
        pattern_reports=reports,
        pack_report=pack_report,
        bytes_changed=bytes_changed,
    )
