"""Pack patched BIN resources back into the Zoom Windows updater PE."""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pefile

from zoom_rhythm.pedals import FourPedalModel, detect_pedal_model, pedal_by_id


@dataclass(frozen=True)
class ResourceTarget:
    type_name: str
    name: str
    lang: str
    rva: int
    offset: int
    size: int
    path: str


@dataclass
class PackReport:
    source_exe: str
    output_exe: str
    replacements: list[dict[str, Any]]
    dry_run: bool
    bytes_changed: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _entry_name(entry: Any) -> str:
    if entry.name is not None:
        raw = entry.name.string
        if isinstance(raw, bytes):
            return raw.decode(errors="replace")
        return str(entry.name)
    return str(entry.id)


def find_bin_resources(pe: pefile.PE) -> list[ResourceTarget]:
    """Locate BIN/<id>/<lang> PE resources (e.g. BIN/129/1041)."""
    if not hasattr(pe, "DIRECTORY_ENTRY_RESOURCE"):
        return []
    found: list[ResourceTarget] = []

    def walk(entries: list[Any], parts: list[str]) -> None:
        for e in entries:
            name = _entry_name(e)
            if hasattr(e, "directory"):
                walk(e.directory.entries, parts + [name])
            else:
                rva = e.data.struct.OffsetToData
                size = e.data.struct.Size
                offset = pe.get_offset_from_rva(rva)
                found.append(
                    ResourceTarget(
                        type_name=parts[0] if parts else "",
                        name=parts[1] if len(parts) > 1 else name,
                        lang=name,
                        rva=rva,
                        offset=offset,
                        size=size,
                        path="/".join(parts + [name]),
                    )
                )

    walk(pe.DIRECTORY_ENTRY_RESOURCE.entries, [])
    return [t for t in found if t.type_name == "BIN"]


def select_bin_resource(targets: list[ResourceTarget], bin_id: str) -> ResourceTarget:
    matches = [t for t in targets if t.name == bin_id]
    if not matches:
        raise FileNotFoundError(f"BIN/{bin_id} resource not found in updater PE")
    # Prefer largest language resource (full payload).
    return max(matches, key=lambda t: t.size)


def pack_updater(
    source_exe: Path,
    output_exe: Path,
    replacements: dict[str, Path],
    *,
    dry_run: bool = False,
) -> PackReport:
    """Replace BIN/<id> resources in-place (same size only) and write a new EXE.

    ``replacements`` maps bin id string (e.g. \"129\") to a file path.
    """
    pe = pefile.PE(str(source_exe))
    targets = find_bin_resources(pe)
    report_repls: list[dict[str, Any]] = []
    total_changed = 0

    for bin_id, blob_path in replacements.items():
        target = select_bin_resource(targets, bin_id)
        blob = blob_path.read_bytes()
        if len(blob) != target.size:
            raise ValueError(
                f"BIN/{bin_id} size mismatch: patched={len(blob)} "
                f"resource={target.size} (in-place pack requires identical size)"
            )
        old = pe.get_data(target.rva, target.size)
        changed = sum(1 for a, b in zip(old, blob) if a != b)
        total_changed += changed
        entry = {
            "bin_id": bin_id,
            "resource_path": target.path,
            "offset": target.offset,
            "rva": target.rva,
            "size": target.size,
            "source": str(blob_path),
            "bytes_changed": changed,
            "identical": changed == 0,
        }
        report_repls.append(entry)
        if not dry_run and changed:
            pe.set_bytes_at_rva(target.rva, blob)

    if not dry_run:
        output_exe.parent.mkdir(parents=True, exist_ok=True)
        if total_changed == 0:
            shutil.copy2(source_exe, output_exe)
        else:
            pe.write(str(output_exe))

    return PackReport(
        source_exe=str(source_exe),
        output_exe=str(output_exe),
        replacements=report_repls,
        dry_run=dry_run,
        bytes_changed=total_changed,
    )


class AmbiguousUpdaterError(RuntimeError):
    """Several pedal models' updaters are present and none was chosen."""


@dataclass(frozen=True)
class StockUpdater:
    path: Path
    pedal: FourPedalModel | None

    @property
    def pedal_id(self) -> str | None:
        return self.pedal.id if self.pedal else None


def find_stock_updaters(fw_root: Path = Path("fw")) -> list[StockUpdater]:
    """All stock updater EXEs under ``fw/extracted``, tagged with their model."""
    matches = sorted(
        p for p in fw_root.joinpath("extracted").rglob("*pdater.exe") if p.is_file()
    )
    return [StockUpdater(path=p, pedal=detect_pedal_model(p)) for p in matches]


def default_stock_exe(fw_root: Path = Path("fw"), *, pedal_id: str | None = None) -> Path:
    """Locate the stock updater, refusing to guess between different models.

    Flashing one model's firmware onto another corrupts presets or bricks the
    unit (zoom-zt2#18), so an unqualified match across several models is an
    error rather than a silent pick.
    """
    found = find_stock_updaters(fw_root)
    if not found:
        raise FileNotFoundError(
            "No Updater.exe under fw/extracted — run scripts/fetch_fw.sh && scripts/extract_129.sh"
        )

    if pedal_id is not None:
        model = pedal_by_id(pedal_id)
        for cand in found:
            if cand.pedal_id == model.id:
                return cand.path
        available = ", ".join(sorted({c.pedal_id or "unknown" for c in found}))
        raise FileNotFoundError(
            f"No {model.name} updater under {fw_root}/extracted (found: {available}). "
            f"Download it from {model.support_url}"
        )

    models = {c.pedal_id for c in found}
    if len(models) > 1:
        listing = "\n".join(f"  {c.pedal_id or 'unknown'}: {c.path}" for c in found)
        raise AmbiguousUpdaterError(
            "Multiple pedal models' updaters found — refusing to guess which one "
            "to flash (wrong-model firmware can brick the pedal):\n"
            f"{listing}\n"
            "Pass --pedal <id> (or --stock-exe <path>) to choose."
        )
    return found[0].path
