"""In-place Metro5 → Metro7 patcher for BIN/129."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoom_rhythm.events import (
    extract_event_blob,
    find_metro_click_pattern,
    synthesize_metro_clicks,
)
from zoom_rhythm.headers import (
    HEADER_SIZE,
    find_header_by_name,
    iter_headers,
    rebuild_header,
)


@dataclass
class PatchResult:
    source: Path
    output: Path
    report: dict[str, Any]

    def write_report(self, path: Path) -> None:
        path.write_text(json.dumps(self.report, indent=2) + "\n")


def patch_metro5_to_metro7(
    data: bytes,
    *,
    patch_events: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Return patched 129 bytes and a report.

    Always rewrites the Metro5 pattern header to Metro7 with time signature 7/4.
    When patch_events is True and a compact metro click stream is found with
    enough room, also overwrite it with a synthesized 7-beat train.
    """
    buf = bytearray(data)
    headers = iter_headers(bytes(buf))
    metro5 = find_header_by_name(headers, "Metro5")

    # Prefer bars=1 when rewriting the compact click train so a 7-beat
    # pattern fits in the stock metro region (~22 bytes).
    out_bars = 1 if patch_events else metro5.bars

    new_header = rebuild_header(
        name="Metro7",
        samples=metro5.samples,
        time_num=7,
        time_den=metro5.time_den,
        bars=out_bars,
        pointer_bytes=metro5.pointer_bytes,
        terminator=metro5.terminator,
    )
    assert len(new_header) == HEADER_SIZE
    buf[metro5.offset : metro5.offset + HEADER_SIZE] = new_header

    report: dict[str, Any] = {
        "target": "Metro5 -> Metro7",
        "header_offset": metro5.offset,
        "before": metro5.to_dict(),
        "after_header_hex": new_header.hex(),
        "time_sig": "7/4",
        "bars": out_bars,
        "pointer_unchanged": metro5.pointer_hex,
        "event_patch": None,
        "notes": [
            "Header time-signature drives the on-device meter / looper grid.",
            "Community RE showed numerator 0x07 already renders as 7 on the UI.",
            "Event-stream format for Metro* is only partially understood; "
            "click-train rewrite is best-effort.",
        ],
    }

    blob = extract_event_blob(data, metro5)
    report["mapped_event_blob"] = blob.to_dict()

    if patch_events:
        found = find_metro_click_pattern(data)
        if found is None:
            report["event_patch"] = {
                "status": "skipped",
                "reason": "no click train found",
            }
        else:
            synth = synthesize_metro_clicks(beats=7, bars=1)
            if len(synth) > len(found.data):
                report["event_patch"] = {
                    "status": "skipped",
                    "reason": "synthesized train longer than stock region",
                    "stock_len": len(found.data),
                    "synth_len": len(synth),
                    "stock_hex": found.data.hex(),
                    "synth_hex": synth.hex(),
                }
            else:
                padded = synth + bytes(len(found.data) - len(synth))
                buf[found.offset : found.offset + len(padded)] = padded
                report["event_patch"] = {
                    "status": "applied",
                    "offset": found.offset,
                    "stock": found.to_dict(),
                    "synth_hex": synth.hex(),
                    "wrote_len": len(padded),
                }

    return bytes(buf), report


def patch_file(
    src: Path,
    dst: Path,
    *,
    patch_events: bool = True,
) -> PatchResult:
    data = src.read_bytes()
    patched, report = patch_metro5_to_metro7(data, patch_events=patch_events)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(patched)
    report["source"] = str(src)
    report["output"] = str(dst)
    report["source_size"] = len(data)
    report["output_size"] = len(patched)
    report["bytes_changed"] = sum(1 for a, b in zip(data, patched) if a != b)
    return PatchResult(source=src, output=dst, report=report)
