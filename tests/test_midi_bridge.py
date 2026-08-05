"""Tests for Wine↔Zoom paced MIDI bridge helpers (no hardware required)."""

from __future__ import annotations

import os
from pathlib import Path

from zoom_rhythm.midi_bridge import (
    WineMidiBridge,
    _midi_message_length,
    pace_write,
)


def test_pace_write_chunks_and_rate(tmp_path: Path) -> None:
    path = tmp_path / "midi"
    path.write_bytes(b"")
    fd = os.open(path, os.O_WRONLY)
    try:
        payload = bytes(range(200))
        pace_write(fd, payload, chunk=64, bytes_per_sec=0)  # no sleep
    finally:
        os.close(fd)
    assert path.read_bytes() == payload


def test_midi_message_lengths() -> None:
    assert _midi_message_length(0x90) == 3
    assert _midi_message_length(0xC0) == 2
    assert _midi_message_length(0xF8) == 1
    assert _midi_message_length(0xF0) is None  # sysex handled separately


def test_split_sysex_for_seq() -> None:
    from zoom_rhythm.midi_bridge import split_sysex_for_seq

    small = b"\xf0\x01\x02\xf7"
    assert split_sysex_for_seq(small, 64) == [small]
    body = bytes(range(200))
    data = b"\xf0" + body + b"\xf7"
    pieces = split_sysex_for_seq(data, 64)
    assert pieces[0].startswith(b"\xf0")
    assert pieces[-1].endswith(b"\xf7")
    # Reassemble: drop leading F0 of first, drop trailing F7 of last, concat
    rebuilt = pieces[0][1:]
    for p in pieces[1:-1]:
        rebuilt += p
    rebuilt += pieces[-1][:-1]
    assert rebuilt == body


def test_dispatch_hw_bytes_sysex_and_short() -> None:
    class _Dummy(WineMidiBridge):
        def __init__(self) -> None:
            # Bypass RawMidiDevice requirement
            self._wine_out = None
            self.emitted: list[bytes] = []

        def _emit_to_wine(self, msg: bytes) -> None:  # type: ignore[override]
            self.emitted.append(msg)

    b = _Dummy()
    buf = bytearray(b"\xf0\x52\x00\x00\x00\xf7\x90\x40\x7f")
    b._dispatch_hw_bytes(buf)
    assert b.emitted == [b"\xf0\x52\x00\x00\x00\xf7", b"\x90\x40\x7f"]
    assert buf == bytearray()


def test_dispatch_waits_for_incomplete_sysex() -> None:
    class _Dummy(WineMidiBridge):
        def __init__(self) -> None:
            self._wine_out = None
            self.emitted: list[bytes] = []

        def _emit_to_wine(self, msg: bytes) -> None:  # type: ignore[override]
            self.emitted.append(msg)

    b = _Dummy()
    buf = bytearray(b"\xf0\x52\x00")
    b._dispatch_hw_bytes(buf)
    assert b.emitted == []
    assert buf == bytearray(b"\xf0\x52\x00")
    buf.extend(b"\x00\xf7")
    b._dispatch_hw_bytes(buf)
    assert b.emitted == [b"\xf0\x52\x00\x00\xf7"]
