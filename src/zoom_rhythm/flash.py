"""Flash / recover helpers for Zoom Four-series pedals (G1 / G1X / B1 / B1X).

Community reality check (do not reinvent):

- mungewell/zoom-zt2: SysEx effect/file transfer in *normal* mode. Explicitly
  notes that Zoom-Firmware-Editor-style updater packing did not work for
  injecting *effects* on G1 Four — but the official updater still flashes
  system BIN resources (including rhythm blob 129) when run properly.
- Official Zoom path: hold both footswitches, plug USB → FIRMWARE UPDATE
  screen → run Windows/Mac updater for *your* exact model.
- Linux practical path: pack patched BIN/129 into the matching stock updater PE,
  then run that EXE under Wine while the pedal is in FIRMWARE UPDATE mode.

Wine MIDI caveat (Linux only): winealsa completes ``midiOutLongMsg`` before
bulk SysEx reaches the USB device. Use the paced ``zoom-rhythm Bridge`` ports
when flashing under Wine (default). On Windows, run the updater natively and
select ``ZOOM G Series`` / ``ZOOM B Series`` (or your pedal's port) directly.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from zoom_rhythm.midi_bridge import (
    BRIDGE_PORT_NAME,
    DEFAULT_BYTES_PER_SEC,
    DEFAULT_CHUNK,
    WineMidiBridge,
    disable_usb_autosuspend_for_zoom,
    resolve_hw_target,
)
from zoom_rhythm.pack import default_stock_exe, pack_updater
from zoom_rhythm.pedals import FourPedalModel, detect_pedal_model, pedal_by_id
from zoom_rhythm.platform_util import (
    find_wine,
    flash_backend,
    needs_wine_bridge,
    updater_midi_hint,
)


@dataclass
class FlashPlan:
    action: str  # flash|recover
    stock_exe: str
    packed_exe: str
    rhythm_blob: str | None
    wine: str | None
    backend: str
    dry_run: bool
    use_bridge: bool = True
    bridge_port: str = BRIDGE_PORT_NAME
    pedal: str | None = None
    steps: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_pedal(
    stock_exe: Path | None,
    pedal_id: str | None,
) -> FourPedalModel | None:
    """Model to flash: explicit ``pedal_id`` wins, else infer from the updater."""
    if pedal_id is not None:
        return pedal_by_id(pedal_id)
    if stock_exe is not None and stock_exe.is_file():
        return detect_pedal_model(stock_exe)
    return None


def build_flash_plan(
    *,
    action: str,
    rhythm_blob: Path | None,
    stock_exe: Path | None = None,
    packed_exe: Path = Path("out/updater_metro7.exe"),
    dry_run: bool = True,
    use_bridge: bool | None = None,
    pedal_id: str | None = None,
) -> FlashPlan:
    stock = stock_exe or default_stock_exe(pedal_id=pedal_id)
    pedal = resolve_pedal(stock, pedal_id)
    wine = find_wine()
    backend = flash_backend()
    if use_bridge is None:
        use_bridge = needs_wine_bridge()
    hw = resolve_hw_target(pedal=pedal)
    plan = FlashPlan(
        action=action,
        stock_exe=str(stock),
        packed_exe=str(packed_exe),
        rhythm_blob=str(rhythm_blob) if rhythm_blob else None,
        wine=wine,
        backend=backend,
        dry_run=dry_run,
        use_bridge=use_bridge,
        pedal=pedal.id if pedal else None,
    )
    plan.checks["pedal"] = pedal.id if pedal else None
    plan.checks["pedal_name"] = pedal.name if pedal else None
    if pedal is None:
        plan.warnings.append(
            "Could not determine the pedal model for this updater — pass --pedal "
            "to be explicit. Cross-model firmware can brick the unit (zoom-zt2#18)."
        )

    plan.checks["stock_exe_exists"] = stock.is_file()
    plan.checks["backend"] = backend
    plan.checks["wine_found"] = wine is not None or backend == "native"
    plan.checks["zoom_midi"] = hw is not None
    plan.checks["rhythm_blob_exists"] = (
        rhythm_blob.is_file() if rhythm_blob is not None else action == "recover"
    )
    if hw is not None:
        plan.checks["zoom_midi_backend"] = hw.kind
        plan.checks["zoom_midi_name"] = hw.name
        if hw.path is not None:
            plan.checks["zoom_rawmidi_path"] = str(hw.path)

    if not plan.checks["stock_exe_exists"]:
        plan.warnings.append(f"Missing stock updater: {stock}")
    if backend == "wine" and not plan.checks["wine_found"]:
        plan.warnings.append(
            "Wine not found. Install wine/wine64, or copy the packed EXE to a "
            "Windows machine and run the official updater there."
        )
    if use_bridge and hw is None:
        plan.warnings.append(
            "No Zoom MIDI device yet — plug the pedal in FIRMWARE UPDATE mode "
            "before flashing so the paced bridge can open it."
        )

    midi_hint = updater_midi_hint(use_bridge=use_bridge)
    runner = "native Windows" if backend == "native" else (wine or "wine")

    if action == "flash":
        if rhythm_blob is None:
            raise ValueError("flash requires --rhythm patched BIN/129")
        plan.steps = [
            "Verify patched BIN/129 size matches stock resource (pack enforces this).",
            f"Pack {rhythm_blob} into stock updater → {packed_exe}",
            "On the pedal: hold BOTH footswitches, then plug USB (FIRMWARE UPDATE screen).",
            "Close Guitar Lab / other Zoom MIDI apps.",
        ]
        if use_bridge:
            plan.steps.append(
                f"Start paced bridge (automatic with flash): virtual port '{BRIDGE_PORT_NAME}'."
            )
        plan.steps.extend(
            [
                f"Run updater ({runner}): {packed_exe}",
                f"In the updater UI select {midi_hint}, click Execute.",
                "Wait for Complete, Exit, unplug, power-cycle, smoke-test the rhythm.",
            ]
        )
    elif action == "recover":
        plan.steps = [
            "Use the virgin stock updater (do not pack).",
            "On the pedal: hold BOTH footswitches, then plug USB (FIRMWARE UPDATE screen).",
        ]
        if use_bridge:
            plan.steps.append(
                f"Start paced bridge (automatic with recover): virtual port '{BRIDGE_PORT_NAME}'."
            )
        plan.steps.extend(
            [
                f"Run updater ({runner}): {stock}",
                f"Select {midi_hint}, Execute, wait for Complete.",
                "This is Zoom's documented recovery for failed updates.",
            ]
        )
        plan.packed_exe = str(stock)
    else:
        raise ValueError(f"unknown action: {action}")

    plan.warnings.append(
        "Unofficial/modified firmware can brick the unit. Keep the stock zip forever."
    )
    plan.warnings.append(
        "zoom-zt2 cannot flash BIN/129; it only manages effects/files over SysEx."
    )
    plan.warnings.append(
        "Interrupted updates have bricked Four-series units (zoom-zt2#109). "
        "Never unplug until Complete; recover with virgin stock in FIRMWARE UPDATE mode."
    )
    plan.warnings.append(
        "Undefined kit sample names crash boot (Firmware-Editor#17). "
        "create-rhythm verifies names against BIN/136."
    )
    if use_bridge:
        plan.warnings.append(
            "Wine→hardware SysEx without the bridge often fails after erase "
            "(winealsa marks LongMsg done before USB drains). Use the bridge ports."
        )
    plan.steps.append(
        "If brick: hold BOTH footswitches + USB → stock updater (`zoom-rhythm recover`)."
    )
    return plan


def pack_for_flash(
    rhythm_blob: Path,
    packed_exe: Path,
    *,
    stock_exe: Path | None = None,
    dry_run: bool = False,
    boot_139: Path | None = None,
    pedal_id: str | None = None,
) -> dict[str, Any]:
    stock = stock_exe or default_stock_exe(pedal_id=pedal_id)
    replacements: dict[str, Path] = {"129": rhythm_blob}
    if boot_139 is not None:
        replacements["139"] = boot_139
    report = pack_updater(
        stock,
        packed_exe,
        replacements,
        dry_run=dry_run,
    )
    return report.to_dict()


def _abort_on_model_mismatch(pedal: FourPedalModel | None, port_name: str) -> None:
    """Last line of defence before bytes reach the pedal."""
    from zoom_rhythm.safety import assess_model_match

    match = assess_model_match(updater_pedal=pedal, port_name=port_name)
    if match["status"] in ("mismatch", "family-mismatch"):
        raise RuntimeError(
            match["message"]
            + " Refusing to flash — cross-model firmware can brick the pedal "
            "(zoom-zt2#18). Disconnect the other pedal, or pass the matching "
            "--pedal / --stock-exe."
        )


def prepare_wine_prefix(prefix: Path | None = None) -> Path:
    """Create/use a dedicated Wine prefix with ALSA (not Pulse) for MIDI/audio."""
    if prefix is None:
        prefix = Path(os.environ.get("ZOOM_WINEPREFIX", Path.home() / ".wine-zoom-rhythm"))
    prefix = prefix.expanduser()
    prefix.mkdir(parents=True, exist_ok=True)
    system_reg = prefix / "system.reg"
    if not system_reg.is_file():
        env = os.environ.copy()
        env["WINEPREFIX"] = str(prefix)
        env.setdefault("WINEDEBUG", "-all")
        subprocess.run(
            [find_wine() or "wine64", "wineboot", "-u"],
            env=env,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return prefix


def run_updater(
    exe: Path,
    *,
    dry_run: bool = False,
    use_bridge: bool | None = None,
    bridge_chunk: int = DEFAULT_CHUNK,
    bridge_bytes_per_sec: float = DEFAULT_BYTES_PER_SEC,
    wine_prefix: Path | None = None,
    pedal: FourPedalModel | None = None,
) -> int:
    if use_bridge is None:
        use_bridge = needs_wine_bridge()
    if not exe.is_file():
        raise FileNotFoundError(exe)

    if flash_backend() == "native":
        return _run_updater_native(exe, dry_run=dry_run, use_bridge=use_bridge)
    return _run_updater_wine(
        exe,
        dry_run=dry_run,
        use_bridge=use_bridge,
        bridge_chunk=bridge_chunk,
        bridge_bytes_per_sec=bridge_bytes_per_sec,
        wine_prefix=wine_prefix,
        pedal=pedal,
    )


def _run_updater_native(
    exe: Path,
    *,
    dry_run: bool,
    use_bridge: bool,
) -> int:
    cmd = [str(exe.resolve())]
    if dry_run:
        print("DRY-RUN would execute:", " ".join(cmd))
        print(updater_midi_hint(use_bridge=False))
        return 0
    print("Launching:", " ".join(cmd))
    print(updater_midi_hint(use_bridge=False))
    print("Ensure the pedal is already on the FIRMWARE UPDATE screen.")
    if use_bridge:
        print(
            "Note: MIDI bridge is not used on Windows — select ZOOM G Series in the updater."
        )
    return subprocess.call(cmd)


def _run_updater_wine(
    exe: Path,
    *,
    dry_run: bool,
    use_bridge: bool,
    bridge_chunk: int,
    bridge_bytes_per_sec: float,
    wine_prefix: Path | None,
    pedal: FourPedalModel | None = None,
) -> int:
    wine = find_wine()
    if wine is None:
        raise RuntimeError("Wine not installed (need wine or wine64)")
    cmd = [wine, str(exe.resolve())]
    if dry_run:
        print("DRY-RUN would execute:", " ".join(cmd))
        if use_bridge:
            print(f"DRY-RUN would start paced MIDI bridge '{BRIDGE_PORT_NAME}'")
        return 0

    for note in disable_usb_autosuspend_for_zoom():
        print(f"usb: {note}")

    prefix = prepare_wine_prefix(wine_prefix)
    env = os.environ.copy()
    env["WINEPREFIX"] = str(prefix)
    env.setdefault("WINEDEBUG", "-all")
    env.setdefault("WINEDLLOVERRIDES", "winepulse.drv=d")

    bridge: WineMidiBridge | None = None
    if use_bridge:
        hw = resolve_hw_target(pedal=pedal)
        if hw is None:
            raise RuntimeError(
                "Zoom MIDI not found. Enter FIRMWARE UPDATE mode (both "
                "footswitches + USB) so the pedal appears, then retry."
            )
        _abort_on_model_mismatch(pedal, hw.name)
        bridge = WineMidiBridge(
            hw,
            chunk=bridge_chunk,
            bytes_per_sec=bridge_bytes_per_sec,
            pedal=pedal,
        )
        bridge.start()
        if hw.kind == "rawmidi":
            print(f"Bridge HW: {hw.path} ({hw.name}) [rawmidi]")
        else:
            print(f"Bridge HW: {hw.name} [{hw.kind}]")
        print(
            f"In the updater, set MIDI IN and MIDI OUT to '{BRIDGE_PORT_NAME}' "
            "(not ZOOM G Series)."
        )
        time.sleep(0.4)

    print("Launching:", " ".join(cmd))
    print(f"WINEPREFIX={prefix}")
    print("Ensure the pedal is already on the FIRMWARE UPDATE screen.")
    try:
        return subprocess.call(cmd, env=env)
    finally:
        if bridge is not None:
            st = bridge.stats()
            print(
                f"bridge stats: tx_msgs={st['tx_msgs']} tx_bytes={st['tx_bytes']} "
                f"rx_bytes={st['rx_bytes']}"
            )
            bridge.stop()


def write_plan(path: Path, plan: FlashPlan) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan.to_dict(), indent=2) + "\n")
