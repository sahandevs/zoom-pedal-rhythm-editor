"""MIDI probe for connected Zoom Four-series pedals (Linux).

Reuses the publicly documented SysEx address ``52 00 6e`` from
mungewell/zoom-zt2 (G1/B1 Four family). This is for *normal* USB-MIDI
mode — not the hardware FIRMWARE UPDATE bootloader screen.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, field
from typing import Any

# Pedal names reported by Zoom USB-MIDI (zoom-zt2 midinames subset).
ZOOM_MIDI_PREFIXES = (
    "ZOOM G Series",
    "ZOOM B Series",
    "ZOOM G1 FOUR",
    "ZOOM G1X FOUR",
    "ZOOM B1 FOUR",
    "ZOOM B1X FOUR",
)


@dataclass
class MidiPortInfo:
    name: str
    direction: str  # input|output


@dataclass
class DeviceInfo:
    connected: bool
    input_port: str | None = None
    output_port: str | None = None
    amidi_ports: list[str] = field(default_factory=list)
    bank: int | None = None
    program: int | None = None
    editor_mode: bool | None = None
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def list_amidi_ports() -> list[str]:
    if not shutil.which("amidi"):
        return []
    try:
        out = subprocess.check_output(["amidi", "-l"], text=True, stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    lines = []
    for line in out.splitlines():
        line = line.strip()
        if line and not line.startswith("Dir"):
            lines.append(line)
    return lines


def list_zoom_ports() -> dict[str, list[str]]:
    try:
        import mido
    except ImportError as exc:
        raise RuntimeError("mido is required: uv add mido python-rtmidi") from exc

    def match(names: list[str]) -> list[str]:
        hits = []
        for port in names:
            for prefix in ZOOM_MIDI_PREFIXES:
                if port.startswith(prefix) or prefix in port:
                    hits.append(port)
                    break
        return hits

    return {
        "inputs": match(mido.get_input_names()),
        "outputs": match(mido.get_output_names()),
        "all_inputs": list(mido.get_input_names()),
        "all_outputs": list(mido.get_output_names()),
    }


def probe_device(*, midiskip: int = 0, timeout: float = 1.0) -> DeviceInfo:
    """Connect to a Zoom pedal and read bank/program if possible."""
    info = DeviceInfo(connected=False, amidi_ports=list_amidi_ports())
    try:
        import mido
    except ImportError:
        info.error = "mido not installed"
        info.notes.append("Install with: uv add mido python-rtmidi")
        return info

    ports = list_zoom_ports()
    if not ports["inputs"] or not ports["outputs"]:
        info.notes.append(
            "No Zoom MIDI ports found. Plug USB, use a data cable, and ensure "
            "the pedal is ON in normal mode (not only FIRMWARE UPDATE screen)."
        )
        if ports["all_inputs"] or ports["all_outputs"]:
            info.notes.append(f"Other MIDI inputs: {ports['all_inputs']}")
            info.notes.append(f"Other MIDI outputs: {ports['all_outputs']}")
        return info

    skip = midiskip
    in_name = None
    for name in ports["inputs"]:
        if skip:
            skip -= 1
            continue
        in_name = name
        break
    skip = midiskip
    out_name = None
    for name in ports["outputs"]:
        if skip:
            skip -= 1
            continue
        out_name = name
        break

    if not in_name or not out_name:
        info.error = "midiskip exhausted available Zoom ports"
        return info

    info.input_port = in_name
    info.output_port = out_name

    try:
        inport = mido.open_input(in_name)
        outport = mido.open_output(out_name)
    except OSError as exc:
        info.error = str(exc)
        return info

    info.connected = True
    try:
        # Drain inbox
        for _ in inport.iter_pending():
            pass

        # Enable editor mode (ack expected)
        outport.send(mido.Message("sysex", data=[0x52, 0x00, 0x6E, 0x50]))
        time.sleep(0.05)
        ack = None
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = inport.poll()
            if msg is None:
                time.sleep(0.01)
                continue
            ack = msg
            break
        info.editor_mode = ack is not None
        if ack is None:
            info.notes.append("No editor-mode ack (pedal may still be usable).")

        # Request bank/program: F0 52 00 6e 33 F7 → CC/PC reply
        for _ in inport.iter_pending():
            pass
        outport.send(mido.Message("sysex", data=[0x52, 0x00, 0x6E, 0x33]))
        bank = None
        program = None
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = inport.poll()
            if msg is None:
                time.sleep(0.01)
                continue
            if msg.type == "control_change" and msg.control == 32:
                bank = msg.value
            elif msg.type == "control_change" and msg.control == 0:
                # coarse bank sometimes
                pass
            elif msg.type == "program_change":
                program = msg.program
            if bank is not None and program is not None:
                break
        info.bank = bank
        info.program = program

        # Leave editor mode
        outport.send(mido.Message("sysex", data=[0x52, 0x00, 0x6E, 0x51]))
        time.sleep(0.02)
        for _ in inport.iter_pending():
            pass

        info.notes.append(
            "SysEx address 52 00 6e (G1/B1 Four family per zoom-zt2). "
            "This probe does not read DSP firmware revision; use the pedal "
            "VERSION screen (power-on with the documented button) for that."
        )
        info.notes.append(
            "Full system firmware flash is separate: enter FIRMWARE UPDATE "
            "mode (hold both footswitches + USB) and run the packed updater."
        )
    finally:
        inport.close()
        outport.close()

    return info
