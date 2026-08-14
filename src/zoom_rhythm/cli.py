"""CLI for Zoom Four-series rhythm RE tools."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from zoom_rhythm.events import (
    decode_tracker_pairs,
    extract_event_blob,
    find_metro_click_pattern,
    synthesize_metro_clicks,
)
from zoom_rhythm.headers import (
    dump_headers_jsonable,
    find_header_by_name,
    iter_headers,
)
from zoom_rhythm.patch import patch_file
from zoom_rhythm.render import render_pattern
from zoom_rhythm.samples import extract_all_samples, load_sample_bank, write_wav
from zoom_rhythm.device import list_amidi_ports, list_zoom_ports, probe_device
from zoom_rhythm.flash import (
    build_flash_plan,
    pack_for_flash,
    resolve_pedal,
    run_updater,
    write_plan,
)
from zoom_rhythm.midi_bridge import (
    BRIDGE_PORT_NAME,
    DEFAULT_BYTES_PER_SEC,
    DEFAULT_CHUNK,
    run_bridge_forever,
)
from zoom_rhythm.pack import AmbiguousUpdaterError, default_stock_exe, pack_updater
from zoom_rhythm.pedals import FOUR_PEDAL_MODELS, pedal_by_id
from zoom_rhythm.custom import (
    RECOMMENDED_REPLACE,
    assess_replace_target,
    create_from_gp,
    list_safe_replace_targets,
    pick_replace_slot,
    rhythm_from_gp_bar,
    rhythm_from_gp_bars,
    slot_payload_capacity,
)
from zoom_rhythm.gpif import extract_drum_bar, extract_drum_bars
from zoom_rhythm.boot import default_boot_139, patch_boot_file, verify_boot_139
from zoom_rhythm.project import (
    apply_project,
    load_project,
    save_project,
    validate_project,
)
from zoom_rhythm.platform_util import flash_backend, needs_wine_bridge, play_wav
from zoom_rhythm.sample_patch import (
    find_sample_entry,
    import_sample_for_slot,
    preview_bank_summary,
    preview_sample_to_wav,
    replace_sample_file,
)
from zoom_rhythm.sequencer import StepPattern
from zoom_rhythm.safety import (
    COMMUNITY_HAZARDS,
    preflight_create,
    preflight_flash,
    print_hazard_banner,
    recovery_steps,
    verify_patched_129_integrity,
)


def _read(path: Path) -> bytes:
    return path.read_bytes()


def _default_129() -> Path:
    return Path("fw/bin/129")


def _default_136() -> Path:
    return Path("fw/bin/136")


def cmd_dump_headers(args: argparse.Namespace) -> int:
    data = _read(args.input)
    payload = dump_headers_jsonable(data, offset=args.offset)
    text = json.dumps(payload, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    else:
        print(text)
    return 0


def cmd_dump_events(args: argparse.Namespace) -> int:
    data = _read(args.input)
    headers = iter_headers(data, offset=args.offset)
    if args.name:
        headers = [find_header_by_name(headers, args.name)]
    out = []
    for h in headers:
        blob = extract_event_blob(data, h)
        entry = blob.to_dict()
        if blob.looks_like_tracker:
            entry["pairs"] = [
                {"delta": a, "value": b} for a, b in decode_tracker_pairs(blob.data)
            ]
        out.append(entry)
    metro = find_metro_click_pattern(data)
    payload = {
        "events": out,
        "metro_click_pattern": metro.to_dict() if metro else None,
    }
    text = json.dumps(payload, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    else:
        print(text)
    return 0


def cmd_patch_metro7(args: argparse.Namespace) -> int:
    result = patch_file(
        args.input,
        args.output,
        patch_events=not args.header_only,
    )
    report_path = args.report or args.output.with_suffix(
        args.output.suffix + ".report.json"
    )
    result.write_report(report_path)
    print(f"wrote {result.output}")
    print(f"report {report_path}")
    print(f"bytes_changed={result.report['bytes_changed']}")
    if result.report.get("event_patch"):
        print(f"event_patch={result.report['event_patch'].get('status')}")
    return 0


def cmd_synth_metro(args: argparse.Namespace) -> int:
    blob = synthesize_metro_clicks(beats=args.beats, bars=args.bars)
    print(blob.hex())
    return 0


def cmd_extract_samples(args: argparse.Namespace) -> int:
    paths = extract_all_samples(args.input, args.output)
    print(f"extracted {len(paths)} wav files to {args.output}")
    for p in paths:
        print(f"  {p.name}")
    return 0


def cmd_list_patterns(args: argparse.Namespace) -> int:
    headers = iter_headers(_read(args.input))
    for h in headers:
        kit = ",".join(s for s in h.samples if s) or "-"
        print(f"{h.index:2d}  {h.name:12s}  {h.time_sig:5s}  bars={h.bars}  kit={kit}")
    return 0


def cmd_play(args: argparse.Namespace) -> int:
    data_129 = _read(args.rhythm)
    bin136 = _read(args.samples)
    bank = load_sample_bank(bin136)
    header = find_header_by_name(iter_headers(data_129), args.pattern)
    pcm, hits = render_pattern(header, data_129, bank, bpm=args.bpm)

    if args.wav:
        out = args.wav
        out.parent.mkdir(parents=True, exist_ok=True)
        write_wav(out, pcm)
        print(
            f"rendered {header.name} @ {args.bpm} BPM → {out} "
            f"({len(hits)} hits, {len(pcm) / 2 / 44100:.2f}s)"
        )
        wav_path = out
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        wav_path = Path(tmp.name)
        tmp.close()
        write_wav(wav_path, pcm)
        print(
            f"playing {header.name} @ {args.bpm} BPM "
            f"({len(hits)} hits, {len(pcm) / 2 / 44100:.2f}s)"
        )

    if not args.no_play:
        try:
            play_wav(wav_path)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
    elif not args.wav:
        print(f"wrote {wav_path}")
    return 0


def _add_pedal_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pedal",
        choices=[m.id for m in FOUR_PEDAL_MODELS],
        default=None,
        help="Pedal model to target. Required when updaters or connected "
        "devices for more than one model are present.",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="zoom-rhythm",
        description="Reverse-engineering tools for Zoom Four-series rhythm patterns (G1/G1X/B1/B1X)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dump-headers", help="Dump pattern headers from BIN/129")
    d.add_argument("input", type=Path, nargs="?", default=_default_129())
    d.add_argument("-o", "--output", type=Path, help="Write JSON here")
    d.add_argument("--offset", type=int, default=None, help="Header table offset")
    d.set_defaults(func=cmd_dump_headers)

    e = sub.add_parser("dump-events", help="Dump event blobs for patterns")
    e.add_argument("input", type=Path, nargs="?", default=_default_129())
    e.add_argument("-o", "--output", type=Path, help="Write JSON here")
    e.add_argument("--offset", type=int, default=None, help="Header table offset")
    e.add_argument("--name", type=str, help="Only this pattern name")
    e.set_defaults(func=cmd_dump_events)

    m = sub.add_parser("patch-metro7", help="Patch Metro5 → Metro7 in BIN/129")
    m.add_argument("input", type=Path, nargs="?", default=_default_129())
    m.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("out/129.metro7"),
        help="Patched output path",
    )
    m.add_argument("--report", type=Path, help="Patch report JSON path")
    m.add_argument(
        "--header-only",
        action="store_true",
        help="Only rewrite the pattern header (no click-train edit)",
    )
    m.set_defaults(func=cmd_patch_metro7)

    s = sub.add_parser("synth-metro", help="Print synthesized metro click hex")
    s.add_argument("--beats", type=int, default=7)
    s.add_argument("--bars", type=int, default=2)
    s.set_defaults(func=cmd_synth_metro)

    xs = sub.add_parser("extract-samples", help="Extract drum samples from BIN/136")
    xs.add_argument("input", type=Path, nargs="?", default=_default_136())
    xs.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("out/samples"),
        help="Directory for .raw + .wav files",
    )
    xs.set_defaults(func=cmd_extract_samples)

    lp = sub.add_parser("list-patterns", help="List rhythm pattern names")
    lp.add_argument("input", type=Path, nargs="?", default=_default_129())
    lp.set_defaults(func=cmd_list_patterns)

    pl = sub.add_parser(
        "play",
        help="Render and play a firmware drum pattern (Linux)",
    )
    pl.add_argument("pattern", type=str, help="Pattern name (e.g. Metro5, 8Beats1)")
    pl.add_argument(
        "--rhythm",
        type=Path,
        default=_default_129(),
        help="BIN/129 path",
    )
    pl.add_argument(
        "--samples",
        type=Path,
        default=_default_136(),
        help="BIN/136 path",
    )
    pl.add_argument("--bpm", type=float, default=100.0, help="Tempo")
    pl.add_argument(
        "--wav",
        type=Path,
        help="Also/write wav here (still plays unless --no-play)",
    )
    pl.add_argument(
        "--no-play",
        action="store_true",
        help="Only render wav, do not open an audio player",
    )
    pl.set_defaults(func=cmd_play)

    pk = sub.add_parser(
        "pack",
        help="Inject patched BIN/129 into the stock Windows updater PE",
    )
    pk.add_argument(
        "--rhythm",
        type=Path,
        default=Path("out/129.metro7"),
        help="Patched BIN/129",
    )
    pk.add_argument(
        "--stock-exe",
        type=Path,
        default=None,
        help="Stock Updater.exe (default: fw/extracted/.../Updater.exe)",
    )
    _add_pedal_arg(pk)
    pk.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("out/updater_metro7.exe"),
        help="Packed updater output",
    )
    pk.add_argument(
        "--samples",
        type=Path,
        default=None,
        help="Optional patched BIN/136 drum samples",
    )
    pk.add_argument(
        "--boot",
        type=Path,
        default=None,
        help="Optional patched BIN/139 for boot splash label (4 ASCII chars)",
    )
    pk.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate sizes/offsets without writing",
    )
    pk.set_defaults(func=cmd_pack)

    inf = sub.add_parser(
        "info",
        help="Probe connected Zoom pedal over USB-MIDI (normal mode)",
    )
    inf.add_argument("--midiskip", type=int, default=0)
    inf.add_argument("-o", "--output", type=Path, help="Write JSON report")
    inf.set_defaults(func=cmd_info)

    ports = sub.add_parser("ports", help="List MIDI / amidi ports")
    ports.set_defaults(func=cmd_ports)

    fl = sub.add_parser(
        "flash",
        help="Pack (unless --skip-pack) and launch Wine updater for FIRMWARE UPDATE mode",
    )
    fl.add_argument(
        "--rhythm",
        type=Path,
        default=Path("out/129.metro7"),
        help="Patched BIN/129 to flash",
    )
    fl.add_argument(
        "--stock-exe",
        type=Path,
        default=None,
        help="Stock Updater.exe",
    )
    _add_pedal_arg(fl)
    fl.add_argument(
        "--packed-exe",
        type=Path,
        default=Path("out/updater_metro7.exe"),
        help="Where to write/read packed updater",
    )
    fl.add_argument(
        "--skip-pack",
        action="store_true",
        help="Do not repack; launch existing --packed-exe",
    )
    fl.add_argument(
        "--dry-run",
        action="store_true",
        help="Show plan / checks only; do not pack or launch Wine",
    )
    fl.add_argument(
        "--plan",
        type=Path,
        default=Path("out/flash-plan.json"),
        help="Write flash plan JSON",
    )
    fl.add_argument(
        "--no-bridge",
        action="store_true",
        help="Talk to ZOOM G Series directly (often times out after erase under Wine)",
    )
    fl.add_argument(
        "--bridge-chunk",
        type=int,
        default=DEFAULT_CHUNK,
        help="Rawmidi write chunk size for paced bridge",
    )
    fl.add_argument(
        "--bridge-bytes-per-sec",
        type=float,
        default=DEFAULT_BYTES_PER_SEC,
        help="SysEx pacing rate toward the pedal",
    )
    fl.set_defaults(func=cmd_flash)

    rc = sub.add_parser(
        "recover",
        help="Reflash virgin stock updater via Wine (Zoom's recovery path)",
    )
    rc.add_argument("--stock-exe", type=Path, default=None)
    _add_pedal_arg(rc)
    rc.add_argument(
        "--dry-run",
        action="store_true",
        help="Show recovery plan only",
    )
    rc.add_argument(
        "--plan",
        type=Path,
        default=Path("out/recover-plan.json"),
    )
    rc.add_argument(
        "--no-bridge",
        action="store_true",
        help="Talk to ZOOM G Series directly (often times out under Wine)",
    )
    rc.add_argument("--bridge-chunk", type=int, default=DEFAULT_CHUNK)
    rc.add_argument(
        "--bridge-bytes-per-sec",
        type=float,
        default=DEFAULT_BYTES_PER_SEC,
    )
    rc.set_defaults(func=cmd_recover)

    wb = sub.add_parser(
        "wine-bridge",
        help=(
            f"Run paced MIDI bridge for Wine flashing "
            f"(select '{BRIDGE_PORT_NAME}' in the updater)"
        ),
    )
    wb.add_argument("--chunk", type=int, default=DEFAULT_CHUNK)
    wb.add_argument(
        "--bytes-per-sec",
        type=float,
        default=DEFAULT_BYTES_PER_SEC,
    )
    wb.add_argument("--port-name", default=BRIDGE_PORT_NAME)
    _add_pedal_arg(wb)
    wb.set_defaults(func=cmd_wine_bridge)

    cr = sub.add_parser(
        "create-rhythm",
        help="Import a Guitar Pro drum bar and inject it into BIN/129",
    )
    cr.add_argument(
        "--gp",
        type=Path,
        required=True,
        help="Guitar Pro 7+ .gp (or score.gpif)",
    )
    cr.add_argument(
        "--bar",
        type=int,
        default=7,
        help="1-based first master bar (default: 7)",
    )
    cr.add_argument(
        "--bar-end",
        type=int,
        default=None,
        help="1-based last master bar for a multi-bar cycle (e.g. 10 with --bar 7)",
    )
    cr.add_argument(
        "--name",
        type=str,
        default="Balatro7",
        help="Pattern name on device (≤8 chars)",
    )
    cr.add_argument(
        "--replace",
        type=str,
        default="HipHop",
        help=f"Stock slot to overwrite (recommended: {', '.join(RECOMMENDED_REPLACE)})",
    )
    cr.add_argument(
        "--track",
        type=str,
        default=None,
        help="Track name (default: first track containing 'Drum')",
    )
    cr.add_argument(
        "--input",
        type=Path,
        default=_default_129(),
        help="Source BIN/129",
    )
    cr.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("out/129.custom"),
        help="Patched BIN/129 output",
    )
    cr.add_argument(
        "--json",
        type=Path,
        default=Path("out/rhythm.json"),
        help="Also write intermediate rhythm JSON",
    )
    cr.add_argument(
        "--samples",
        type=Path,
        default=_default_136(),
        help="BIN/136 used to verify kit sample names exist",
    )
    cr.add_argument(
        "--no-ambients",
        action="store_true",
        help="Do not auto-layer KikAmb/HHCAmb/SnrAmb (stock grooves do)",
    )
    cr.add_argument(
        "--force",
        action="store_true",
        help="Allow replace targets that fail strict groove validation",
    )
    cr.add_argument(
        "--no-auto-replace",
        action="store_true",
        help="Do not switch to a larger stock slot when the pattern exceeds --replace capacity",
    )
    cr.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse GP and show plan only (no 129 write)",
    )
    cr.set_defaults(func=cmd_create_rhythm)

    pb = sub.add_parser(
        "patch-boot",
        help="Patch the 4-char boot splash label in BIN/139 (under the ZOOM logo)",
    )
    pb.add_argument(
        "--text",
        type=str,
        required=True,
        help="Exactly 4 ASCII characters (stock is '2.00'; UI shows v2.0)",
    )
    pb.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Source BIN/139 (default: extracted stock resource)",
    )
    pb.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("out/139.custom"),
        help="Patched BIN/139 output",
    )
    pb.set_defaults(func=cmd_patch_boot)

    cb = sub.add_parser(
        "check-boot",
        help="Inspect BIN/139 boot version field",
    )
    cb.add_argument(
        "input",
        type=Path,
        nargs="?",
        default=None,
        help="BIN/139 to check (default: extracted stock resource)",
    )
    cb.set_defaults(func=cmd_check_boot)

    ig = sub.add_parser(
        "import-gp",
        help="Dump one GP drum bar as JSON (no firmware patch)",
    )
    ig.add_argument("--gp", type=Path, required=True)
    ig.add_argument("--bar", type=int, default=7)
    ig.add_argument("--track", type=str, default=None)
    ig.add_argument("-o", "--output", type=Path, default=None)
    ig.set_defaults(func=cmd_import_gp)

    st = sub.add_parser(
        "safe-targets",
        help="List BIN/129 slots safe for create-rhythm --replace",
    )
    st.add_argument("input", type=Path, nargs="?", default=_default_129())
    st.set_defaults(func=cmd_safe_targets)

    hazards = sub.add_parser(
        "hazards",
        help="List community brick/crash modes and recovery steps",
    )
    hazards.set_defaults(func=cmd_hazards)

    gui = sub.add_parser("gui", help="Launch desktop GUI")
    gui.set_defaults(func=cmd_gui)

    proj = sub.add_parser("project", help="Multi-pattern rhythm projects")
    proj_sub = proj.add_subparsers(dest="project_cmd", required=True)

    pv = proj_sub.add_parser("validate", help="Validate a project JSON file")
    pv.add_argument("project", type=Path)
    pv.set_defaults(func=cmd_project_validate)

    pa = proj_sub.add_parser("apply", help="Apply all patterns and optionally pack")
    pa.add_argument("project", type=Path)
    pa.add_argument("--dry-run", action="store_true")
    pa.add_argument("--no-pack", action="store_true")
    pa.set_defaults(func=cmd_project_apply)

    pi = proj_sub.add_parser("init", help="Create a starter project JSON")
    pi.add_argument("-o", "--output", type=Path, default=Path("out/project.json"))
    pi.add_argument("--name", type=str, default="My rhythms")
    pi.add_argument("--gp", type=Path, default=None)
    pi.add_argument("--pattern-name", type=str, default="Balatro7")
    pi.add_argument("--bar", type=int, default=7)
    pi.add_argument("--bar-end", type=int, default=None)
    pi.add_argument("--replace", type=str, default="HipHop")
    pi.add_argument("--no-ambients", action="store_true")
    pi.add_argument("--metro7", action="store_true", help="Also patch Metro5→Metro7")
    pi.set_defaults(func=cmd_project_init)

    smp = sub.add_parser("samples", help="Firmware drum sample (BIN/136) tools")
    smp_sub = smp.add_subparsers(dest="samples_cmd", required=True)

    sl = smp_sub.add_parser("list", help="List samples in BIN/136")
    sl.add_argument("input", type=Path, nargs="?", default=_default_136())
    sl.add_argument("--json", action="store_true")
    sl.set_defaults(func=cmd_samples_list)

    sp = smp_sub.add_parser("preview", help="Export & optionally play a firmware sample")
    sp.add_argument("name", type=str, help="e.g. Kik1 or Kik1.raw")
    sp.add_argument("input", type=Path, nargs="?", default=_default_136())
    sp.add_argument("--wav", type=Path, help="Output wav path")
    sp.add_argument("--play", action="store_true")
    sp.set_defaults(func=cmd_samples_preview)

    sv = smp_sub.add_parser("validate", help="Check WAV fits sample slot")
    sv.add_argument("name", type=str)
    sv.add_argument("--wav", type=Path, required=True)
    sv.add_argument("input", type=Path, nargs="?", default=_default_136())
    sv.set_defaults(func=cmd_samples_validate)

    sr = smp_sub.add_parser("replace", help="Replace one sample in BIN/136")
    sr.add_argument("name", type=str)
    sr.add_argument("--wav", type=Path, required=True)
    sr.add_argument("input", type=Path, nargs="?", default=_default_136())
    sr.add_argument("-o", "--output", type=Path, default=Path("out/136.custom"))
    sr.set_defaults(func=cmd_samples_replace)

    seq = sub.add_parser("sequencer", help="Step-sequencer pattern tools")
    seq_sub = seq.add_subparsers(dest="sequencer_cmd", required=True)
    se = seq_sub.add_parser("export", help="Export grid JSON or rhythm JSON")
    se.add_argument("--grid", type=Path, help="Step grid JSON from the beat editor")
    se.add_argument("--name", type=str, default="Custom1")
    se.add_argument("--time-num", type=int, default=4)
    se.add_argument("--time-den", type=int, default=4)
    se.add_argument("--bars", type=int, default=1)
    se.add_argument("--steps-per-beat", type=int, default=4)
    se.add_argument("--rhythm", action="store_true", help="Export injectable rhythm JSON")
    se.add_argument("-o", "--output", type=Path, default=None)
    se.set_defaults(func=cmd_sequencer_export)

    return p


def _resolve_import_rhythm(args: argparse.Namespace, data: bytes):
    """Build rhythm + effective replace slot, mirroring create_from_gp()."""
    ambients = not args.no_ambients
    if args.bar_end is not None:
        bars = extract_drum_bars(
            args.gp,
            list(range(args.bar, args.bar_end + 1)),
            track_name=args.track,
        )
        rhythm = rhythm_from_gp_bars(
            bars,
            name=args.name,
            ambients=ambients,
            crash_only_first_bar=True,
        )
        if ambients:
            try:
                pick_replace_slot(data, len(rhythm.encode()), prefer=args.replace)
            except ValueError:
                ambients = False
                rhythm = rhythm_from_gp_bars(
                    bars,
                    name=args.name,
                    ambients=False,
                    crash_only_first_bar=True,
                )
    else:
        bar = extract_drum_bar(args.gp, bar_number=args.bar, track_name=args.track)
        rhythm = rhythm_from_gp_bar(
            bar, name=args.name, ambients=ambients
        )
    replace_used = args.replace
    if not args.no_auto_replace:
        enc_len = len(rhythm.encode())
        if slot_payload_capacity(data, args.replace) < enc_len:
            replace_used = pick_replace_slot(data, enc_len, prefer=args.replace)
    return rhythm, ambients, replace_used


def cmd_create_rhythm(args: argparse.Namespace) -> int:
    print_hazard_banner()
    data = _read(args.input)
    preview, ambients_eff, replace_for_pf = _resolve_import_rhythm(args, data)
    pf = preflight_create(
        data_129=data,
        replace=replace_for_pf,
        kit=preview.kit,
        samples_136=args.samples,
        force=args.force,
    )
    if args.dry_run:
        payload = {
            "dry_run": True,
            "gp": str(args.gp),
            "bar": args.bar,
            "bar_end": args.bar_end,
            "would_replace": args.replace,
            "replace_used": replace_for_pf,
            "replace_assessment": assess_replace_target(data, replace_for_pf),
            "safe_targets": list_safe_replace_targets(data),
            "encoded_len": len(preview.encode()),
            "payload_capacity": slot_payload_capacity(data, replace_for_pf),
            "name": args.name,
            "bars": preview.bars,
            "length_ticks": preview.length_ticks,
            "ambients": ambients_eff,
            "kit": preview.kit,
            "output": str(args.output),
            "preflight": pf.to_dict(),
            "recovery_steps": recovery_steps(),
        }
        print(json.dumps(payload, indent=2))
        return 0 if pf.ok else 1
    if not pf.ok:
        print(json.dumps(pf.to_dict(), indent=2))
        print("preflight BLOCKED — fix blockers or pass --force where allowed", file=sys.stderr)
        return 1
    report = create_from_gp(
        args.gp,
        bar=args.bar,
        bar_end=args.bar_end,
        name=args.name,
        replace=args.replace,
        src_129=args.input,
        dst_129=args.output,
        json_out=args.json,
        track=args.track,
        ambients=not args.no_ambients,
        force=args.force,
        auto_replace=not args.no_auto_replace,
        samples_136=args.samples,
    )
    # Post-write integrity vs stock.
    blockers = verify_patched_129_integrity(
        data,
        args.output.read_bytes(),
        replaced_name=report.get("replace_used", args.replace),
    )
    report["preflight_warnings"] = pf.warnings
    report["integrity_blockers"] = blockers
    report["recovery_steps"] = recovery_steps()
    print(json.dumps(report, indent=2))
    if blockers:
        print("integrity check FAILED:", blockers, file=sys.stderr)
        return 1
    print(f"wrote {args.output}")
    if args.json:
        print(f"wrote {args.json}")
    print("Next: pack → flash only after dry-run. Recovery: zoom-rhythm recover")
    return 0


def cmd_safe_targets(args: argparse.Namespace) -> int:
    data = _read(args.input)
    safe = list_safe_replace_targets(data)
    payload = {
        "recommended": list(RECOMMENDED_REPLACE),
        "safe": safe,
        "assessments": [assess_replace_target(data, n) for n in safe],
        "hazards": [h.to_dict() for h in COMMUNITY_HAZARDS],
        "recovery_steps": recovery_steps(),
    }
    print(json.dumps(payload, indent=2))
    return 0 if safe else 1


def cmd_hazards(args: argparse.Namespace) -> int:
    print_hazard_banner()
    payload = {
        "hazards": [h.to_dict() for h in COMMUNITY_HAZARDS],
        "recovery_steps": recovery_steps(),
    }
    print(json.dumps(payload, indent=2))
    return 0


def cmd_project_validate(args: argparse.Namespace) -> int:
    project = load_project(args.project)
    errors = validate_project(project)
    payload = {"ok": not errors, "errors": errors, "project": project.to_dict()}
    print(json.dumps(payload, indent=2))
    return 0 if not errors else 1


def cmd_project_apply(args: argparse.Namespace) -> int:
    print_hazard_banner()
    project = load_project(args.project)
    errors = validate_project(project)
    if errors:
        print(json.dumps({"errors": errors}, indent=2), file=sys.stderr)
        return 1
    result = apply_project(project, dry_run=args.dry_run, pack=not args.no_pack)
    print(json.dumps(result.to_dict(), indent=2))
    if args.dry_run:
        print("dry-run OK")
    else:
        print(f"wrote {result.output_129}")
        if result.pack_report and project.output_exe:
            print(f"packed {project.output_exe}")
    return 0


def cmd_project_init(args: argparse.Namespace) -> int:
    from zoom_rhythm.project import PatternPatch, RhythmProject

    project = RhythmProject(name=args.name)
    if args.gp:
        spec = PatternPatch(
            name=args.pattern_name,
            source="gp",
            gp=args.gp,
            bar=args.bar,
            bar_end=args.bar_end,
            replace=args.replace,
            ambients=not args.no_ambients,
        )
        project.patterns.append(spec)
    if args.metro7:
        project.patterns.append(PatternPatch(name="Metro7", source="metro7"))
    save_project(project, args.output)
    print(json.dumps(project.to_dict(), indent=2))
    print(f"wrote {args.output}")
    return 0


def cmd_samples_list(args: argparse.Namespace) -> int:
    data = _read(args.input)
    payload = preview_bank_summary(data)
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for s in payload["samples"]:
            print(
                f"{s['name']:14s}  {s['size']:6d} B  "
                f"{s['duration_ms']:6.0f} ms  {s['frames']} frames"
            )
    return 0


def cmd_samples_preview(args: argparse.Namespace) -> int:
    data = _read(args.input)
    out = args.wav or Path(tempfile.gettempdir()) / f"zoom_{args.name.replace('.raw', '')}.wav"
    info = preview_sample_to_wav(data, args.name, out)
    print(json.dumps(info.to_dict(), indent=2))
    if args.play:
        try:
            play_wav(out)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
    else:
        print(f"wrote {out}")
    return 0


def cmd_samples_validate(args: argparse.Namespace) -> int:
    data = _read(args.input)
    entry = find_sample_entry(data, args.name)
    pcm, report = import_sample_for_slot(entry, args.wav, auto_fit=False)
    print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.ok else 1


def cmd_samples_replace(args: argparse.Namespace) -> int:
    report = replace_sample_file(args.input, args.name, args.wav, args.output)
    print(json.dumps(report.to_dict(), indent=2))
    if report.ok:
        print(f"wrote {args.output}")
    return 0 if report.ok else 1


def cmd_sequencer_export(args: argparse.Namespace) -> int:
    if args.grid:
        pattern = StepPattern.from_dict(json.loads(args.grid.read_text()))
    else:
        pattern = StepPattern(
            name=args.name,
            time_num=args.time_num,
            time_den=args.time_den,
            bars=args.bars,
            steps_per_beat=args.steps_per_beat,
        )
    out = args.output or Path(f"out/{pattern.name}.json")
    payload = pattern.to_rhythm_json() if args.rhythm else pattern.to_dict()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps({"output": str(out), "hits": len(pattern.hits)}, indent=2))
    return 0


def cmd_gui(_args: argparse.Namespace) -> int:
    from zoom_rhythm.gui import run_gui

    run_gui()
    return 0


def cmd_import_gp(args: argparse.Namespace) -> int:
    bar = extract_drum_bar(args.gp, bar_number=args.bar, track_name=args.track)
    text = json.dumps(bar.to_dict(), indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
        print(f"wrote {args.output}")
    print(text)
    return 0


def cmd_patch_boot(args: argparse.Namespace) -> int:
    print_hazard_banner()
    src = args.input or default_boot_139()
    result = patch_boot_file(src, args.output, text=args.text)
    payload = result.to_dict()
    payload["notes"] = [
        "Flash with: zoom-rhythm pack --rhythm out/129.balatro7 --boot out/139.custom",
    ]
    print(json.dumps(payload, indent=2))
    print(f"wrote {args.output}")
    return 0


def cmd_check_boot(args: argparse.Namespace) -> int:
    path = args.input or default_boot_139()
    check = verify_boot_139(path.read_bytes())
    payload = check.to_dict()
    payload["path"] = str(path)
    payload["notes"] = [
        "The boot splash shows 'v' + this field (stock → v2.0).",
        "Non-numeric or custom text hangs the pedal on the ZOOM logo.",
        "Recovery: virgin stock updater via `zoom-rhythm recover` (no --boot).",
    ]
    print(json.dumps(payload, indent=2))
    return 0 if check.ok else 1


def cmd_pack(args: argparse.Namespace) -> int:
    print_hazard_banner()
    try:
        stock = args.stock_exe or default_stock_exe(pedal_id=args.pedal)
    except (AmbiguousUpdaterError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    pf = preflight_flash(
        rhythm_blob=args.rhythm,
        stock_exe=stock,
        require_wine=False,
        pedal_id=args.pedal,
    )
    if not pf.checks.get("stock_exe_exists") or not pf.checks.get("rhythm_blob_exists"):
        print(json.dumps(pf.to_dict(), indent=2))
        return 1
    match = pf.checks.get("model_match") or {}
    if match.get("status") in ("mismatch", "family-mismatch"):
        # Not fatal here (the target pedal may simply not be plugged in), but
        # flashing this EXE to the connected pedal would be.
        print(f"WARNING: {match['message']}", file=sys.stderr)
    print(f"packing for: {pf.checks.get('updater_pedal') or 'unknown model'} ({stock})")
    replacements = {"129": args.rhythm}
    if args.samples is not None:
        replacements["136"] = args.samples
    if args.boot is not None:
        boot_check = verify_boot_139(args.boot.read_bytes())
        if not boot_check.ok:
            print(json.dumps(boot_check.to_dict(), indent=2), file=sys.stderr)
            return 1
        replacements["139"] = args.boot
    report = pack_updater(
        stock,
        args.output,
        replacements,
        dry_run=args.dry_run,
    )
    print(json.dumps(report.to_dict(), indent=2))
    if args.dry_run:
        print("dry-run OK" if report.bytes_changed or report.replacements else "dry-run")
    else:
        print(f"wrote {args.output} (bytes_changed={report.bytes_changed})")
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    info = probe_device(midiskip=args.midiskip)
    text = json.dumps(info.to_dict(), indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)
    return 0 if info.connected or info.amidi_ports is not None else 1


def cmd_ports(args: argparse.Namespace) -> int:
    from zoom_rhythm.midi_bridge import list_rawmidi_devices, resolve_hw_target

    hw = resolve_hw_target()
    payload = {
        "amidi": list_amidi_ports(),
        "zoom": list_zoom_ports(),
        "rawmidi": [
            {"path": str(d.path), "name": d.name, "amidi": d.amidi_id}
            for d in list_rawmidi_devices()
        ],
        "bridge_hw": None
        if hw is None
        else {"kind": hw.kind, "name": hw.name, "path": str(hw.path) if hw.path else None},
        "wine_bridge_port": BRIDGE_PORT_NAME,
    }
    print(json.dumps(payload, indent=2))
    return 0


def cmd_flash(args: argparse.Namespace) -> int:
    print_hazard_banner()
    use_bridge = not args.no_bridge and needs_wine_bridge()
    pf = preflight_flash(
        rhythm_blob=args.rhythm,
        stock_exe=args.stock_exe,
        require_wine=not args.dry_run and flash_backend() == "wine",
        pedal_id=args.pedal,
    )
    try:
        plan = build_flash_plan(
            action="flash",
            rhythm_blob=args.rhythm,
            stock_exe=args.stock_exe,
            packed_exe=args.packed_exe,
            dry_run=args.dry_run,
            use_bridge=use_bridge,
            pedal_id=args.pedal,
        )
    except (AmbiguousUpdaterError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    plan.warnings.extend(pf.warnings)
    plan.checks["preflight_ok"] = pf.ok
    write_plan(args.plan, plan)
    print(json.dumps({"preflight": pf.to_dict(), "plan": plan.to_dict()}, indent=2))

    if not pf.ok:
        print("preflight BLOCKED — see blockers / recovery_steps", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"dry-run plan written to {args.plan}")
        return 0 if plan.checks.get("stock_exe_exists") else 1

    if not args.skip_pack:
        pack_report = pack_for_flash(
            args.rhythm,
            args.packed_exe,
            stock_exe=args.stock_exe,
            dry_run=False,
            pedal_id=args.pedal,
        )
        print("pack:", json.dumps(pack_report, indent=2))

    print("RECOVERY if anything goes wrong:", file=sys.stderr)
    for step in recovery_steps():
        print(f"  - {step}", file=sys.stderr)
    return run_updater(
        args.packed_exe,
        dry_run=False,
        use_bridge=use_bridge,
        bridge_chunk=args.bridge_chunk,
        bridge_bytes_per_sec=args.bridge_bytes_per_sec,
        pedal=resolve_pedal(Path(plan.stock_exe), args.pedal),
    )


def cmd_recover(args: argparse.Namespace) -> int:
    print_hazard_banner()
    use_bridge = not args.no_bridge and needs_wine_bridge()
    pf = preflight_flash(rhythm_blob=None, stock_exe=args.stock_exe, pedal_id=args.pedal)
    try:
        plan = build_flash_plan(
            action="recover",
            rhythm_blob=None,
            stock_exe=args.stock_exe,
            dry_run=args.dry_run,
            use_bridge=use_bridge,
            pedal_id=args.pedal,
        )
    except (AmbiguousUpdaterError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    plan.warnings.extend(pf.warnings)
    write_plan(args.plan, plan)
    print(json.dumps({"preflight": pf.to_dict(), "plan": plan.to_dict()}, indent=2))
    if args.dry_run:
        print(f"dry-run recovery plan written to {args.plan}")
        return 0 if plan.checks.get("stock_exe_exists") else 1
    if not pf.ok:
        print("preflight BLOCKED — missing stock updater", file=sys.stderr)
        return 1
    stock = Path(plan.stock_exe)
    return run_updater(
        stock,
        dry_run=False,
        use_bridge=use_bridge,
        bridge_chunk=args.bridge_chunk,
        bridge_bytes_per_sec=args.bridge_bytes_per_sec,
        pedal=resolve_pedal(stock, args.pedal),
    )


def cmd_wine_bridge(args: argparse.Namespace) -> int:
    print(
        "Start the Wine updater in another terminal. "
        f"Select MIDI IN/OUT = '{args.port_name}'."
    )
    return run_bridge_forever(
        chunk=args.chunk,
        bytes_per_sec=args.bytes_per_sec,
        port_name=args.port_name,
        pedal=pedal_by_id(args.pedal) if args.pedal else None,
    )


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    raise SystemExit(args.func(args))
