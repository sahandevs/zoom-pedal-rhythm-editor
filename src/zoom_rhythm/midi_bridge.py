"""Paced MIDI bridge so Wine can flash Zoom updaters on Linux.

Why this exists
---------------
Wine's winealsa ``midiOutLongMsg`` path calls ``snd_seq_event_output_direct``
and immediately marks the MIDIHDR done. Large firmware SysEx blocks (often
~4 KiB, MS+/Four updater style) are then raced against a short device ACK
timeout. Small messages (erase) succeed; bulk writes time out with
"data transmit timeout" / "Now Erasing…" stuck progress.

Disabling winepulse does not fix this — the failure is MIDI/ALSA, not PCM.

This bridge:

1. Exposes virtual ports Wine selects as MIDI OUT / MIDI IN
2. Accepts SysEx on the virtual OUT quickly (software)
3. Forwards to Zoom with pacing via rawmidi **or** ALSA-seq (rtmidi)
4. Forwards device replies back to Wine's virtual IN

Usage: start the bridge, put the pedal in FIRMWARE UPDATE mode, run the
updater under Wine, and choose the ``zoom-rhythm Bridge`` ports (not
``ZOOM G Series`` directly).
"""

from __future__ import annotations

import argparse
import os
import select
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from zoom_rhythm.pedals import (
    FourPedalModel,
    ZOOM_MIDI_NAME_HINTS,
    detect_family_from_port_name,
    detect_pedal_from_port_name,
)

BRIDGE_PORT_NAME = "zoom-rhythm Bridge"
DEFAULT_CHUNK = 64  # USB-MIDI wMaxPacketSize on ZOOM G Series full-speed
DEFAULT_BYTES_PER_SEC = 8_000  # ~2.5× classic MIDI; under updater ACK timeouts

# Re-export for callers that imported ZOOM_NAME_HINTS from this module.
ZOOM_NAME_HINTS = ZOOM_MIDI_NAME_HINTS


@dataclass(frozen=True)
class RawMidiDevice:
    card: int
    device: int
    name: str
    path: Path

    @property
    def amidi_id(self) -> str:
        return f"hw:{self.card},{self.device}"


@dataclass(frozen=True)
class HwTarget:
    """Resolved hardware path for the bridge."""

    kind: str  # rawmidi | seq
    name: str
    path: Path | None = None
    seq_port: str | None = None


def list_rawmidi_devices() -> list[RawMidiDevice]:
    """Discover ``/dev/snd/midiC*D*`` nodes via ``/proc/asound``."""
    cards_path = Path("/proc/asound/cards")
    if not cards_path.is_file():
        return []

    card_names: dict[int, str] = {}
    for line in cards_path.read_text().splitlines():
        line = line.strip()
        if not line or not line[0].isdigit():
            continue
        try:
            num_s, rest = line.split("[", 1)
            card = int(num_s.strip())
            short, _, long_name = rest.partition("]:")
            name = long_name.strip() or short.strip()
            card_names[card] = name
        except ValueError:
            continue

    found: list[RawMidiDevice] = []
    for card, name in sorted(card_names.items()):
        card_dir = Path(f"/proc/asound/card{card}")
        if not card_dir.is_dir():
            continue
        midi_procs = sorted(card_dir.glob("midi*"))
        if not midi_procs:
            continue
        for midi_proc in midi_procs:
            try:
                dev = int(midi_proc.name.replace("midi", ""))
            except ValueError:
                dev = 0
            node = Path(f"/dev/snd/midiC{card}D{dev}")
            if node.exists():
                found.append(RawMidiDevice(card=card, device=dev, name=name, path=node))
    return found


def list_zoom_rawmidi(devices: list[RawMidiDevice] | None = None) -> list[RawMidiDevice]:
    """Every rawmidi node whose card name looks like a Zoom pedal."""
    return [d for d in (devices or list_rawmidi_devices()) if _name_looks_like_zoom(d.name)]


def find_zoom_rawmidi(
    *,
    pedal: FourPedalModel | None = None,
    prefer_substring: str | None = None,
) -> RawMidiDevice | None:
    zoom = list_zoom_rawmidi()
    if pedal is not None:
        for d in zoom:
            if detect_pedal_from_port_name(d.name) is pedal:
                return d
        # Model-specific match failed; fall back to same-family generic names
        # ("ZOOM B Series"), which is how pedals enumerate in update mode.
        for d in zoom:
            if detect_family_from_port_name(d.name) == pedal.family:
                return d
    if prefer_substring:
        for d in zoom:
            if prefer_substring.upper() in d.name.upper():
                return d
    return zoom[0] if zoom else None


def _name_looks_like_zoom(name: str) -> bool:
    upper = name.upper()
    return any(h.upper() in upper for h in ZOOM_NAME_HINTS)


def find_zoom_seq_ports(*, pedal: FourPedalModel | None = None) -> dict[str, str | None]:
    """Return Zoom ALSA-seq port names visible to rtmidi/mido."""
    try:
        import rtmidi
    except ImportError:
        return {"input": None, "output": None}

    try:
        midiin = rtmidi.MidiIn()
        midiout = rtmidi.MidiOut()
    except (RuntimeError, SystemError, OSError):
        return {"input": None, "output": None}

    in_ports = list(midiin.get_ports())
    out_ports = list(midiout.get_ports())
    midiin.delete()
    midiout.delete()

    def pick(ports: list[str]) -> str | None:
        zoom = [p for p in ports if _name_looks_like_zoom(p) and BRIDGE_PORT_NAME not in p]
        if pedal is not None:
            for p in zoom:
                if detect_pedal_from_port_name(p) is pedal:
                    return p
            for p in zoom:
                if detect_family_from_port_name(p) == pedal.family:
                    return p
        return zoom[0] if zoom else None

    return {"input": pick(in_ports), "output": pick(out_ports)}


def resolve_hw_target(*, pedal: FourPedalModel | None = None) -> HwTarget | None:
    """Prefer rawmidi on Linux; fall back to mido port names on Windows/macOS."""
    import sys

    if not sys.platform.startswith("linux"):
        return _resolve_hw_target_mido(pedal=pedal)
    raw = find_zoom_rawmidi(pedal=pedal)
    if raw is not None:
        return HwTarget(kind="rawmidi", name=raw.name, path=raw.path)
    ports = find_zoom_seq_ports(pedal=pedal)
    if ports["input"] and ports["output"]:
        return HwTarget(
            kind="seq",
            name=ports["output"],
            seq_port=ports["output"],
        )
    return _resolve_hw_target_mido(pedal=pedal)


def _resolve_hw_target_mido(*, pedal: FourPedalModel | None = None) -> HwTarget | None:
    try:
        import mido
    except ImportError:
        return None
    try:
        names = [n for n in mido.get_output_names() if _name_looks_like_zoom(n)]
    except Exception:  # noqa: BLE001 - no usable MIDI backend (e.g. headless ALSA)
        return None
    if pedal is not None:
        for name in names:
            if detect_pedal_from_port_name(name) is pedal:
                return HwTarget(kind="mido", name=name, seq_port=name)
        for name in names:
            if detect_family_from_port_name(name) == pedal.family:
                return HwTarget(kind="mido", name=name, seq_port=name)
    if names:
        return HwTarget(kind="mido", name=names[0], seq_port=names[0])
    return None


def list_zoom_midi_names() -> list[str]:
    """Names of all Zoom-looking MIDI endpoints, for ambiguity reporting."""
    names = [d.name for d in list_zoom_rawmidi()]
    if names:
        return names
    ports = find_zoom_seq_ports()
    return [p for p in (ports["output"], ports["input"]) if p]


def find_zoom_rawmidi_or_raise(*, pedal: FourPedalModel | None = None) -> HwTarget:
    """Back-compat helper name used by flash.py — resolves any usable Zoom MIDI path."""
    target = resolve_hw_target(pedal=pedal)
    if target is None:
        raise RuntimeError(
            "No Zoom MIDI device found (rawmidi or ALSA seq). "
            "Enter FIRMWARE UPDATE mode (both footswitches + USB) and retry."
        )
    return target


def disable_usb_autosuspend_for_zoom() -> list[str]:
    """Best-effort: keep Zoom USB powered during long SysEx transfers."""
    notes: list[str] = []
    for vendor in Path("/sys/bus/usb/devices").glob("*"):
        id_vendor = vendor / "idVendor"
        if not id_vendor.is_file():
            continue
        try:
            if id_vendor.read_text().strip().lower() != "1686":
                continue
        except OSError:
            continue
        control = vendor / "power" / "control"
        try:
            before = control.read_text().strip()
            if before != "on":
                control.write_text("on")
                notes.append(f"{vendor.name}: power/control {before} → on")
            else:
                notes.append(f"{vendor.name}: power/control already on")
        except OSError as exc:
            notes.append(f"{vendor.name}: could not set power/control ({exc})")
    return notes


def pace_write(fd: int, data: bytes, *, chunk: int, bytes_per_sec: float) -> None:
    """Write ``data`` to a rawmidi fd in chunks, optionally rate-limited."""
    if not data:
        return
    delay = 0.0
    if bytes_per_sec > 0:
        delay = chunk / float(bytes_per_sec)
    offset = 0
    while offset < len(data):
        piece = data[offset : offset + chunk]
        view = memoryview(piece)
        while view:
            n = os.write(fd, view)
            if n <= 0:
                raise OSError("rawmidi write returned 0")
            view = view[n:]
        offset += len(piece)
        if delay > 0 and offset < len(data):
            time.sleep(delay)


def split_sysex_for_seq(data: bytes, chunk: int) -> list[bytes]:
    """Split one SysEx into ALSA-seq-friendly pieces (first F0…, last …F7)."""
    if not data:
        return []
    if data[0] != 0xF0 or data[-1] != 0xF7 or len(data) <= chunk:
        return [data]
    body = data[1:-1]
    pieces: list[bytes] = []
    # First fragment includes F0
    first_take = min(chunk - 1, len(body))
    pieces.append(b"\xf0" + body[:first_take])
    offset = first_take
    while offset < len(body):
        take = min(chunk, len(body) - offset)
        # Leave room to append F7 on the final fragment
        if offset + take >= len(body):
            pieces.append(body[offset:] + b"\xf7")
            break
        pieces.append(body[offset : offset + take])
        offset += take
    else:
        # body fit exactly in previous non-final pieces — append lone F7
        if not pieces[-1].endswith(b"\xf7"):
            pieces.append(b"\xf7")
    return pieces


def pace_seq_sysex(send, data: bytes, *, chunk: int, bytes_per_sec: float) -> None:
    """Send SysEx via a callable ``send(list[int])`` with pacing / splitting."""
    pieces = split_sysex_for_seq(data, chunk)
    delay = (chunk / float(bytes_per_sec)) if bytes_per_sec > 0 else 0.0
    for i, piece in enumerate(pieces):
        send(list(piece))
        if delay > 0 and i + 1 < len(pieces):
            time.sleep(delay)


def _open_rtmidi_port(midi, port_name: str) -> None:
    """Open an rtmidi port by name (rtmidi wants a numeric index)."""
    ports = list(midi.get_ports())
    try:
        idx = ports.index(port_name)
    except ValueError as exc:
        raise RuntimeError(f"MIDI port not found: {port_name!r} (have {ports})") from exc
    midi.open_port(idx)


class WineMidiBridge:
    """Virtual Wine ports ↔ Zoom hardware with paced SysEx egress."""

    def __init__(
        self,
        hw: HwTarget | RawMidiDevice,
        *,
        chunk: int = DEFAULT_CHUNK,
        bytes_per_sec: float = DEFAULT_BYTES_PER_SEC,
        port_name: str = BRIDGE_PORT_NAME,
        pedal: FourPedalModel | None = None,
    ) -> None:
        if isinstance(hw, RawMidiDevice):
            self.hw = HwTarget(kind="rawmidi", name=hw.name, path=hw.path)
        else:
            self.hw = hw
        self.pedal = pedal
        self.chunk = chunk
        self.bytes_per_sec = bytes_per_sec
        self.port_name = port_name
        self._stop = threading.Event()
        self._wine_in = None
        self._wine_out = None
        self._hw_fd_out: int | None = None
        self._hw_fd_in: int | None = None
        self._hw_midi_out = None
        self._hw_midi_in = None
        self._tx_bytes = 0
        self._rx_bytes = 0
        self._tx_msgs = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        import rtmidi

        if self.hw.kind == "rawmidi":
            assert self.hw.path is not None
            self._hw_fd_out = os.open(self.hw.path, os.O_WRONLY)
            self._hw_fd_in = os.open(self.hw.path, os.O_RDONLY | os.O_NONBLOCK)
        else:
            ports = find_zoom_seq_ports(pedal=self.pedal)
            if not ports["input"] or not ports["output"]:
                raise RuntimeError("Zoom ALSA-seq ports disappeared before bridge start")
            self._hw_midi_out = rtmidi.MidiOut()
            _open_rtmidi_port(self._hw_midi_out, ports["output"])
            self._hw_midi_in = rtmidi.MidiIn()
            self._hw_midi_in.ignore_types(sysex=False, timing=True, active_sense=True)
            _open_rtmidi_port(self._hw_midi_in, ports["input"])
            self._hw_midi_in.set_callback(self._on_hw_message)

        self._wine_in = rtmidi.MidiIn(name=self.port_name)
        self._wine_in.ignore_types(sysex=False, timing=True, active_sense=True)
        self._wine_in.open_virtual_port(self.port_name)
        self._wine_in.set_callback(self._on_wine_message)

        self._wine_out = rtmidi.MidiOut(name=self.port_name)
        self._wine_out.open_virtual_port(self.port_name)

        if self.hw.kind == "rawmidi":
            self._reader = threading.Thread(
                target=self._hw_read_loop, name="zoom-hw-midi", daemon=True
            )
            self._reader.start()

    def stop(self) -> None:
        self._stop.set()
        if self._wine_in is not None:
            try:
                self._wine_in.cancel_callback()
            except Exception:
                pass
            try:
                self._wine_in.close_port()
            except Exception:
                pass
            self._wine_in = None
        if self._wine_out is not None:
            try:
                self._wine_out.close_port()
            except Exception:
                pass
            self._wine_out = None
        if self._hw_midi_in is not None:
            try:
                self._hw_midi_in.cancel_callback()
                self._hw_midi_in.close_port()
            except Exception:
                pass
            self._hw_midi_in = None
        if self._hw_midi_out is not None:
            try:
                self._hw_midi_out.close_port()
            except Exception:
                pass
            self._hw_midi_out = None
        for attr in ("_hw_fd_out", "_hw_fd_in"):
            fd = getattr(self, attr, None)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

    def stats(self) -> dict[str, int | str]:
        with self._lock:
            return {
                "tx_bytes": self._tx_bytes,
                "rx_bytes": self._rx_bytes,
                "tx_msgs": self._tx_msgs,
                "backend": self.hw.kind,
            }

    def _on_wine_message(self, event, _data=None) -> None:
        message, _delta = event
        if not message:
            return
        raw = bytes(message)
        try:
            self._send_to_hw(raw)
        except OSError as exc:
            print(f"bridge: HW write failed: {exc}", file=sys.stderr)

    def _on_hw_message(self, event, _data=None) -> None:
        message, _delta = event
        if not message:
            return
        raw = bytes(message)
        with self._lock:
            self._rx_bytes += len(raw)
        self._emit_to_wine(raw)

    def _send_to_hw(self, data: bytes) -> None:
        if self.hw.kind == "rawmidi":
            fd = self._hw_fd_out
            if fd is None:
                return
            pace_write(
                fd,
                data,
                chunk=self.chunk,
                bytes_per_sec=self.bytes_per_sec,
            )
        else:
            if self._hw_midi_out is None:
                return
            pace_seq_sysex(
                self._hw_midi_out.send_message,
                data,
                chunk=self.chunk,
                bytes_per_sec=self.bytes_per_sec,
            )
        with self._lock:
            self._tx_bytes += len(data)
            self._tx_msgs += 1

    def _hw_read_loop(self) -> None:
        fd = self._hw_fd_in
        if fd is None:
            return
        buf = bytearray()
        while not self._stop.is_set():
            try:
                r, _, _ = select.select([fd], [], [], 0.1)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                chunk = os.read(fd, 256)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not chunk:
                continue
            with self._lock:
                self._rx_bytes += len(chunk)
            buf.extend(chunk)
            self._dispatch_hw_bytes(buf)

    def _dispatch_hw_bytes(self, buf: bytearray) -> None:
        """Parse MIDI byte stream from rawmidi into messages for Wine."""
        while buf:
            status = buf[0]
            if status == 0xF0:
                try:
                    end = buf.index(0xF7)
                except ValueError:
                    return
                msg = bytes(buf[: end + 1])
                del buf[: end + 1]
                self._emit_to_wine(msg)
            elif status & 0x80:
                length = _midi_message_length(status)
                if length is None:
                    if status >= 0xF8:
                        self._emit_to_wine(bytes([status]))
                        del buf[0]
                        continue
                    del buf[0]
                    continue
                if len(buf) < length:
                    return
                msg = bytes(buf[:length])
                del buf[:length]
                self._emit_to_wine(msg)
            else:
                del buf[0]

    def _emit_to_wine(self, msg: bytes) -> None:
        if self._wine_out is None:
            return
        try:
            self._wine_out.send_message(list(msg))
        except Exception as exc:
            print(f"bridge: Wine IN send failed: {exc}", file=sys.stderr)


def _midi_message_length(status: int) -> int | None:
    if status in (0xF1, 0xF3):
        return 2
    if status == 0xF2:
        return 3
    if status >= 0xF4:
        return 1
    hi = status & 0xF0
    if hi in (0xC0, 0xD0):
        return 2
    if hi in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
        return 3
    return None


def run_bridge_forever(
    *,
    chunk: int = DEFAULT_CHUNK,
    bytes_per_sec: float = DEFAULT_BYTES_PER_SEC,
    port_name: str = BRIDGE_PORT_NAME,
    pedal: FourPedalModel | None = None,
) -> int:
    zoom_names = list_zoom_midi_names()
    if pedal is None and len(zoom_names) > 1:
        print(
            f"Warning: {len(zoom_names)} Zoom devices connected {zoom_names} — "
            "bridging the first one. Pass --pedal to choose.",
            file=sys.stderr,
        )
    target = resolve_hw_target(pedal=pedal)
    if target is None:
        print("No Zoom MIDI device found (rawmidi or ALSA seq).", file=sys.stderr)
        print(
            "Plug the pedal (FIRMWARE UPDATE or normal) and check `cat /proc/asound/cards`.",
            file=sys.stderr,
        )
        devices = list_rawmidi_devices()
        if devices:
            print("Other rawmidi devices:", file=sys.stderr)
            for d in devices:
                print(f"  {d.path}  ({d.name})", file=sys.stderr)
        ports = find_zoom_seq_ports()
        print(f"seq ports: {ports}", file=sys.stderr)
        return 1

    for note in disable_usb_autosuspend_for_zoom():
        print(f"usb: {note}")

    bridge = WineMidiBridge(
        target,
        chunk=chunk,
        bytes_per_sec=bytes_per_sec,
        port_name=port_name,
        pedal=pedal,
    )
    if target.kind == "rawmidi":
        print(f"Hardware: {target.path} ({target.name}) [rawmidi]")
    else:
        print(f"Hardware: {target.name} [alsa-seq]")
    print(f"Virtual ports: '{port_name}' (use for BOTH MIDI IN and MIDI OUT in the updater)")
    print(f"Pacing: chunk={chunk} B, rate≈{bytes_per_sec:.0f} B/s")
    print("Leave this running, then launch the Wine updater.")
    print("Ctrl+C to stop.")
    bridge.start()
    try:
        while True:
            time.sleep(2.0)
            st = bridge.stats()
            if st["tx_msgs"] or st["rx_bytes"]:
                print(
                    f"stats: backend={st['backend']} tx_msgs={st['tx_msgs']} "
                    f"tx_bytes={st['tx_bytes']} rx_bytes={st['rx_bytes']}"
                )
    except KeyboardInterrupt:
        print("\nStopping bridge…")
    finally:
        bridge.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK)
    p.add_argument("--bytes-per-sec", type=float, default=DEFAULT_BYTES_PER_SEC)
    p.add_argument("--port-name", default=BRIDGE_PORT_NAME)
    p.add_argument(
        "--pedal",
        default=None,
        help="Pedal id to bridge when several Zoom devices are connected "
        "(g1-four, g1x-four, b1-four, b1x-four)",
    )
    args = p.parse_args(argv)
    from zoom_rhythm.pedals import pedal_by_id

    return run_bridge_forever(
        chunk=args.chunk,
        bytes_per_sec=args.bytes_per_sec,
        port_name=args.port_name,
        pedal=pedal_by_id(args.pedal) if args.pedal else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
