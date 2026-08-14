"""Community-derived safety hazards and preflight checks for Zoom rhythm patches.

Sources (not exhaustive):

- Zoom-Firmware-Editor#17 — undefined kit samples → boot crash; BIN/129 mixes
  pattern data with looper/rhythm *code*; overwriting wrong regions is risky.
- mungewell/zoom-zt2#109 — interrupted official update can brick (won't power
  on); recovery attempt = FIRMWARE UPDATE mode (both FS) + virgin updater.
- Zoom manuals / Gear Page G3 thread — do not unplug mid-update; re-enter
  update mode and reflash stock; factory reset ≠ firmware restore.
- Zoom-Firmware-Editor README — wrong shared modules (e.g. CMN_DRV) freeze
  pedals (effects path; we do not touch effects).
- zoom-zt2 README — updater-PE effect injection failed on G1 Four; SysEx tools
  do **not** flash system BIN/129.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from zoom_rhythm.custom import assess_replace_target, list_safe_replace_targets
from zoom_rhythm.headers import find_header_by_name, iter_headers
from zoom_rhythm.pack import AmbiguousUpdaterError, default_stock_exe
from zoom_rhythm.pedals import (
    FourPedalModel,
    detect_family_from_port_name,
    detect_pedal_from_port_name,
    detect_pedal_model,
)
from zoom_rhythm.samples import list_sample_names


@dataclass(frozen=True)
class Hazard:
    id: str
    severity: str  # fatal | danger | warn
    title: str
    detail: str
    source: str
    mitigation: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


COMMUNITY_HAZARDS: list[Hazard] = [
    Hazard(
        id="boot-139-version",
        severity="warn",
        title="BIN/139 boot label is experimental",
        detail=(
            "The 4-character field under the boot logo is normally stock '2.00'. "
            "Custom text is supported but untested on every label."
        ),
        source="local Four-series v2.00 RE",
        mitigation=(
            "Keep virgin stock updater for recovery. "
            "If boot hangs after flash, run zoom-rhythm recover."
        ),
    ),
    Hazard(
        id="undefined-samples",
        severity="fatal",
        title="Undefined kit sample names crash boot",
        detail=(
            "Injecting a pattern header that names .raw files not present in "
            "BIN/136 made devices crash while booting."
        ),
        source="https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17",
        mitigation="Only use sample names that exist in fw/bin/136; tool verifies this.",
    ),
    Hazard(
        id="overwrite-code-in-129",
        severity="fatal",
        title="BIN/129 mixes pattern data with executable code",
        detail=(
            "Rhythm event streams are interleaved with other data (presumed code). "
            "Blindly expanding or zero-filling a slot can overwrite neighbors or code."
        ),
        source="https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17",
        mitigation=(
            "Only overlay onto verified slots (HipHop/Fusion); keep stock tail; "
            "never change BIN/129 file size."
        ),
    ),
    Hazard(
        id="interrupted-update",
        severity="danger",
        title="Interrupted firmware update can brick the pedal",
        detail=(
            "Users report pedals that won't power on after a stuck/timeout update. "
            "Device inquiry may show a zero/faulty identity."
        ),
        source="https://github.com/mungewell/zoom-zt2/issues/109",
        mitigation=(
            "Never unplug mid-update. Recovery: hold BOTH footswitches, plug USB "
            "(FIRMWARE UPDATE), reflash the virgin stock updater. Keep the stock zip forever."
        ),
    ),
    Hazard(
        id="factory-reset-not-fw",
        severity="warn",
        title="Factory reset does not restore firmware",
        detail=(
            "All-initialize / factory reset restores patches/settings, not a corrupted "
            "system image. Only reflashing stock firmware recovers a bad BIN/129."
        ),
        source="Zoom manuals; community update-failure threads",
        mitigation="Use `zoom-rhythm recover` (stock updater in FIRMWARE UPDATE mode).",
    ),
    Hazard(
        id="zt2-not-system-flash",
        severity="warn",
        title="zoom-zt2 cannot flash system rhythm firmware",
        detail=(
            "zoom-zt2 does SysEx effect/file transfer in normal mode. It does not "
            "replace BIN/129. Official updater (or Wine) in FIRMWARE UPDATE mode is required."
        ),
        source="https://github.com/mungewell/zoom-zt2",
        mitigation="Use pack + flash/recover in this toolkit, not zoom-zt2, for rhythm blobs.",
    ),
    Hazard(
        id="wine-direct-midi-timeout",
        severity="warn",
        title="Wine → ZOOM G Series direct MIDI often times out after erase",
        detail=(
            "winealsa marks midiOutLongMsg complete before bulk SysEx drains over "
            "USB. Erase (small SysEx) can succeed; data write then hits transmit timeout. "
            "Disabling winepulse alone does not fix this."
        ),
        source="winealsa midi_out_long_data; community Wine+Zoom updater reports",
        mitigation=(
            "Use `zoom-rhythm flash` / `recover` (starts paced bridge) or "
            "`zoom-rhythm wine-bridge`, and select MIDI ports named "
            "'zoom-rhythm Bridge' — not ZOOM G Series. Prefer real Windows if bridge fails."
        ),
    ),
    Hazard(
        id="wrong-model-fw",
        severity="danger",
        title="Wrong-model or cross-product firmware is unsafe",
        detail=(
            "Flashing G1X images onto G1 (and similar cross-flashes) caused preset errors "
            "or partial boots. Always pack custom rhythm edits into the stock updater "
            "for your exact model (G1, G1X, B1, or B1X Four)."
        ),
        source="https://github.com/mungewell/zoom-zt2/issues/18",
        mitigation="Only pack into your pedal's matching v2.00 Windows updater EXE.",
    ),
]


@dataclass
class PreflightReport:
    ok: bool
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)
    hazards: list[dict[str, Any]] = field(default_factory=list)
    recovery_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def recovery_steps() -> list[str]:
    return [
        "Power off. Hold BOTH footswitches, then plug USB → FIRMWARE UPDATE screen.",
        "Close Guitar Lab / other Zoom MIDI apps.",
        "Run the virgin stock updater (Wine: `zoom-rhythm recover`, or Windows EXE).",
        "Select MIDI ports = ZOOM G Series, Execute, wait for Complete — do not unplug.",
        "Unplug, power-cycle. If still dead, retry the same stock flash once more.",
        "Factory reset will NOT fix bad firmware — only a stock reflash will.",
    ]


def print_hazard_banner(file=None) -> None:
    lines = [
        "WARNING: unofficial firmware can brick your Zoom pedal.",
        "Community failure modes this tool tries to avoid:",
    ]
    for h in COMMUNITY_HAZARDS:
        lines.append(f"  [{h.severity}] {h.title}")
        lines.append(f"           → {h.mitigation}")
    lines.append("Recovery: hold BOTH footswitches + USB, then `zoom-rhythm recover`.")
    text = "\n".join(lines)
    print(text, file=file)


def preflight_create(
    *,
    data_129: bytes,
    replace: str,
    kit: list[str],
    samples_136: Path | None,
    force: bool = False,
) -> PreflightReport:
    report = PreflightReport(ok=True, hazards=[h.to_dict() for h in COMMUNITY_HAZARDS])
    report.recovery_steps = recovery_steps()

    assessment = assess_replace_target(data_129, replace)
    report.checks["replace_assessment"] = assessment
    report.checks["safe_targets"] = list_safe_replace_targets(data_129)
    if not assessment["ok"]:
        msg = (
            f"Replace slot {replace!r} failed verification: "
            + "; ".join(assessment["reasons"])
        )
        if force:
            report.warnings.append(msg + " (--force)")
        else:
            report.blockers.append(msg)
            report.ok = False

    bank: set[str] | None = None
    if samples_136 is not None and samples_136.is_file():
        bank = set(list_sample_names(samples_136.read_bytes()))
        report.checks["sample_bank_count"] = len(bank)
    else:
        report.blockers.append(
            f"BIN/136 missing at {samples_136}; cannot verify kit samples "
            "(undefined samples crash boot — issue #17)."
        )
        report.ok = False

    if bank is not None:
        missing = sorted({s for s in kit if s and s not in bank})
        report.checks["missing_samples"] = missing
        if missing:
            report.blockers.append(
                "Kit names missing from BIN/136 (boot crash risk): " + ", ".join(missing)
            )
            report.ok = False

    # Size must remain identical for PE resource replace.
    report.checks["source_129_size"] = len(data_129)
    report.warnings.append(
        "Keep a virgin copy of your pedal's official v2.00 updater zip forever "
        "(interrupted updates have bricked units — zt2#109)."
    )
    report.warnings.append(
        "Do not unplug USB until the updater shows Complete."
    )
    return report


def _connected_zoom_port_name() -> str | None:
    """Name of a connected Zoom MIDI endpoint, or ``None`` if none/unavailable."""
    try:
        from zoom_rhythm.midi_bridge import list_zoom_midi_names

        names = list_zoom_midi_names()
    except Exception:  # noqa: BLE001 - probing must never break preflight
        return None
    return names[0] if names else None


def assess_model_match(
    *,
    updater_pedal: FourPedalModel | None,
    port_name: str | None,
) -> dict[str, Any]:
    """Compare the model an updater targets against the connected pedal.

    In FIRMWARE UPDATE mode pedals enumerate under a generic series name
    ("ZOOM B Series"), so an exact model can rarely be confirmed — only a
    contradiction is treated as a blocker.
    """
    result: dict[str, Any] = {
        "updater_pedal": updater_pedal.id if updater_pedal else None,
        "device_port": port_name,
        "device_pedal": None,
        "device_family": None,
        "status": "unknown",
        "message": "",
    }
    if updater_pedal is None:
        result["message"] = (
            "Could not tell which pedal model this updater is for — "
            "verify it matches your pedal before flashing."
        )
        return result
    if not port_name:
        result["status"] = "unverified"
        result["message"] = (
            f"No Zoom MIDI device visible yet; cannot confirm it is a {updater_pedal.name}."
        )
        return result

    device_pedal = detect_pedal_from_port_name(port_name)
    device_family = detect_family_from_port_name(port_name)
    result["device_pedal"] = device_pedal.id if device_pedal else None
    result["device_family"] = device_family

    if device_pedal is not None:
        if device_pedal.id == updater_pedal.id:
            result["status"] = "match"
            result["message"] = f"Connected pedal and updater are both {updater_pedal.name}."
        else:
            result["status"] = "mismatch"
            result["message"] = (
                f"Updater is for {updater_pedal.name} but the connected pedal reports "
                f"{device_pedal.name} ({port_name!r})."
            )
        return result

    if device_family is not None and device_family != updater_pedal.family:
        result["status"] = "family-mismatch"
        result["message"] = (
            f"Updater is for {updater_pedal.name} ({updater_pedal.family}) but the "
            f"connected device reports a {device_family} pedal ({port_name!r})."
        )
        return result

    result["status"] = "family-match" if device_family else "unverified"
    result["message"] = (
        f"Device {port_name!r} does not report an exact model; "
        f"confirm it really is a {updater_pedal.name} before flashing."
    )
    return result


def preflight_flash(
    *,
    rhythm_blob: Path | None,
    stock_exe: Path | None = None,
    require_wine: bool = True,
    pedal_id: str | None = None,
) -> PreflightReport:
    from zoom_rhythm.flash import find_wine
    from zoom_rhythm.platform_util import flash_backend

    report = PreflightReport(ok=True, hazards=[h.to_dict() for h in COMMUNITY_HAZARDS])
    report.recovery_steps = recovery_steps()
    if stock_exe is not None:
        stock = stock_exe
    else:
        try:
            stock = default_stock_exe(pedal_id=pedal_id)
        except AmbiguousUpdaterError as exc:
            report.blockers.append(str(exc))
            report.ok = False
            report.checks["stock_exe"] = None
            report.checks["stock_exe_exists"] = False
            report.checks["flash_backend"] = flash_backend()
            return report
        except FileNotFoundError as exc:
            report.blockers.append(str(exc))
            report.ok = False
            report.checks["stock_exe"] = None
            report.checks["stock_exe_exists"] = False
            report.checks["flash_backend"] = flash_backend()
            return report
    wine = find_wine()
    report.checks["stock_exe"] = str(stock)
    report.checks["stock_exe_exists"] = stock.is_file()
    report.checks["flash_backend"] = flash_backend()
    report.checks["wine"] = wine
    if not stock.is_file():
        report.blockers.append(f"Missing virgin stock updater: {stock}")
        report.ok = False
    if require_wine and flash_backend() == "wine" and wine is None:
        report.warnings.append(
            "Wine not found — flash on Windows with the packed EXE, or install wine64."
        )

    updater_pedal = detect_pedal_model(stock) if stock.is_file() else None
    report.checks["updater_pedal"] = updater_pedal.id if updater_pedal else None
    match = assess_model_match(
        updater_pedal=updater_pedal,
        port_name=_connected_zoom_port_name(),
    )
    report.checks["model_match"] = match
    if match["status"] in ("mismatch", "family-mismatch"):
        report.blockers.append(
            match["message"] + " Refusing — cross-model firmware can brick the pedal "
            "(zoom-zt2#18). Use your pedal's own v2.00 updater."
        )
        report.ok = False
    elif match["message"]:
        report.warnings.append(match["message"])

    if rhythm_blob is not None:
        report.checks["rhythm_blob"] = str(rhythm_blob)
        report.checks["rhythm_blob_exists"] = rhythm_blob.is_file()
        if not rhythm_blob.is_file():
            report.blockers.append(f"Missing patched 129: {rhythm_blob}")
            report.ok = False
        else:
            blob = rhythm_blob.read_bytes()
            report.checks["rhythm_blob_size"] = len(blob)
            # Best-effort: if Balatro7/Metro7 present, verify kit vs 136 when available.
            try:
                headers = iter_headers(blob)
                names = {h.name for h in headers}
                report.checks["has_custom_or_metro7"] = bool(
                    names & {"Balatro7", "Metro7"} or "Metro5" not in names
                )
            except Exception as e:  # noqa: BLE001
                report.warnings.append(f"Could not parse patched 129 headers: {e}")

    report.warnings.append(
        "Flash only in FIRMWARE UPDATE mode (both footswitches + USB). "
        "Normal-mode SysEx tools will not write BIN/129."
    )
    report.warnings.append(
        "If the pedal won't boot after a failed flash: same update mode + virgin stock updater."
    )
    return report


def verify_patched_129_integrity(
    stock: bytes,
    patched: bytes,
    *,
    replaced_name: str | None = None,
) -> list[str]:
    """Return blocker strings if patched blob looks unsafe vs stock."""
    blockers: list[str] = []
    if len(stock) != len(patched):
        blockers.append(
            f"BIN/129 size changed ({len(stock)} → {len(patched)}); "
            "PE resource replace and on-device layout require identical size."
        )
        return blockers
    if stock == patched:
        blockers.append("patched 129 is identical to stock (nothing to flash)")
    # Neighbor integrity when we know which slot was replaced.
    if replaced_name:
        try:
            from zoom_rhythm.events import END_MARKERS, extract_event_blob

            headers = iter_headers(stock)
            target = find_header_by_name(headers, replaced_name)
            stock_blob = extract_event_blob(stock, target)
            slot_start = stock_blob.slot_offset
            slot_end = stock_blob.slot_end
            pay_rel = stock_blob.payload_offset - slot_start
            region_len = slot_end - slot_start
            pattern_end_rel = pay_rel + len(stock_blob.data)
            has_slot_tail = (
                pattern_end_rel < region_len
                and slot_end >= 2
                and stock[slot_end - 1] == 0xF0
                and stock[slot_end - 2] in END_MARKERS
            )
            if has_slot_tail:
                tail = stock[slot_end - 2 : slot_end]
                if patched[slot_end - 2 : slot_end] != tail:
                    blockers.append(
                        f"Slot tail at {slot_end - 2} changed "
                        f"({tail.hex()} → {patched[slot_end - 2:slot_end].hex()}); "
                        "refusing — would corrupt the next pattern slot."
                    )
            if slot_end + 2 <= len(stock):
                neighbor_prefix = stock[slot_end : slot_end + 2]
                if patched[slot_end : slot_end + 2] != neighbor_prefix:
                    blockers.append(
                        f"Neighbor prefix at {slot_end} changed "
                        f"({neighbor_prefix.hex()} → {patched[slot_end:slot_end + 2].hex()}); "
                        "refusing — would corrupt the next pattern slot."
                    )
            pay_rel = stock_blob.payload_offset - slot_start
            pattern_len = len(stock_blob.data)
            tail_start = slot_start + pay_rel + pattern_len
            if tail_start < slot_end:
                stock_tail = stock[tail_start:slot_end]
                patched_tail = patched[tail_start:slot_end]
                if patched_tail != stock_tail:
                    blockers.append(
                        f"Shared slot tail at {tail_start} changed "
                        f"(pattern region is only {pattern_len} B); "
                        "refusing — would hang boot on the ZOOM logo."
                    )
        except Exception as e:  # noqa: BLE001
            blockers.append(f"integrity check failed: {e}")
    return blockers
