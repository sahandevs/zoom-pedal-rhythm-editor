# zoom-rhythm

**Disclaimer:** A lot of this project was written using AI but I've tested it under linux and for B1X Four model. So use it at your own risk.

![](./docs/gui.png)
![](./docs/b1X4.png)

Cross-platform toolkit (CLI + GUI) for Zoom **G1 / G1X / B1 / B1X Four** custom drum patterns in firmware `BIN/129`. Patch grooves, pack into your pedal’s stock Windows updater (v2.00), and flash — **natively on Windows** or via **Wine + MIDI bridge on Linux**.

## Quick start

```bash
cd zoom-pedal-rhythm-editor
uv sync

# 1) Download official Windows firmware zip (default: B1X Four)
./scripts/fetch_fw.sh
# or: ./scripts/fetch_fw.sh g1-four

# 2) Extract BIN/129, 136, 139 from the updater
./scripts/extract_129.sh

# 3) Dump pattern headers
uv run zoom-rhythm dump-headers fw/bin/129 -o out/headers.json

# 4) Extract & play drum patterns from firmware
uv run zoom-rhythm extract-samples            # → out/samples/*.wav
uv run zoom-rhythm list-patterns
uv run zoom-rhythm play Metro5 --bpm 120
uv run zoom-rhythm play 8Beats1 --bpm 100 --wav out/8Beats1.wav
uv run zoom-rhythm play Metro7 --rhythm out/129.metro7 --bpm 120

# 5) Inspect events (HipHop-style + metro click train)
uv run zoom-rhythm dump-events fw/bin/129 --name HipHop -o out/hiphop.json

# 6) Build Metro7 patch (header + best-effort click rewrite)
uv run zoom-rhythm patch-metro7 fw/bin/129 -o out/129.metro7

# Header-only (safer / no click-train edit)
uv run zoom-rhythm patch-metro7 fw/bin/129 -o out/129.metro7.header --header-only

# Tests
uv run pytest
```

## What you get

| Path | Purpose |
|------|---------|
| `fw/bin/129` | Stock rhythm blob (gitignored) |
| `out/129.metro7` | Patched blob: `Metro5` → `Metro7` @ 7/4 |
| `out/*.report.json` | Offsets / before-after hex |
| `docs/format.md` | Header + event format notes |

## GUI

```bash
uv run zoom-rhythm gui
# or launch with no args (same as gui):
uv run zoom-rhythm
```

One simple screen:

1. **Browse** for the official Zoom **Updater.exe** (or the firmware `.zip` — blobs are extracted automatically).
2. See all **stock drum loops** → **Replace** with a Guitar Pro file or the built-in beat grid.
3. **Build & save updater**, then **Flash to pedal** (plain-language steps in the app).

No manual `fw/bin/129` paths or project JSON required for normal use.

## Multi-pattern projects

Define several rhythm patches in one JSON file and apply them in a single pass:

```bash
# Starter project (Balatro7 + Metro7)
uv run zoom-rhythm project init --gp fixtures/balatro.gp --bar 7 --bar-end 10 \
  --pattern-name Balatro7 --metro7 -o out/project.json

uv run zoom-rhythm project validate out/project.json
uv run zoom-rhythm project apply out/project.json
```

Example: `fixtures/example.project.json`. Each pattern replaces a different stock slot (`HipHop`, `Samba1`, `Metro5`, …).

## Platform notes

| OS | Flash | MIDI |
|----|-------|------|
| **Windows** | Run packed `Updater.exe` directly (no Wine) | Select **ZOOM G Series** in updater |
| **Linux** | Wine + optional paced **zoom-rhythm Bridge** | Bridge ports in updater (default) |

## Single executable

```bash
./scripts/build_exe.sh              # build for the current OS -> dist/zoom-rhythm
./scripts/build_exe.sh --windows    # cross-build on Linux     -> dist/zoom-rhythm.exe

dist/zoom-rhythm gui
dist/zoom-rhythm project apply out/project.json
dist/zoom-rhythm --help
```

The `--windows` build runs PyInstaller under Wine. On first use it downloads a
standalone Windows CPython (~40 MB) into `~/.cache/zoom-rhythm` and unpacks it
into a dedicated prefix (`~/.wine-zoom-build`), leaving your flashing prefix
untouched. Add `--windowed` for a GUI-only exe with no console window.

Firmware blobs (`fw/bin/129`, stock updater) are **not** bundled — place them next to the exe or set `ZOOM_RHYTHM_FW`.

## Beat editor (drum machine)

In the GUI **Replace** dialog, use the built-in beat grid: click cells to place
hits (blue = normal, gold = accent). Set time signature, bars, and steps per
beat (16ths = 4). Preview uses firmware samples from BIN/136.

CLI export:

```bash
uv run zoom-rhythm sequencer export --grid mygrid.json --rhythm -o out/custom.json
```

## Firmware samples (BIN/136)

List, preview, and replace drum sounds. The GUI accepts **drag-and-drop** (WAV, MP3, FLAC, OGG, M4A, …); files are converted to mono 44.1 kHz and trimmed/padded to fit the stock slot. CLI uses the same import path (ffmpeg required for non-WAV).

```bash
uv run zoom-rhythm samples list fw/bin/136
uv run zoom-rhythm samples preview Kik1 --play
uv run zoom-rhythm samples validate Kik1 --wav mykick.wav
uv run zoom-rhythm samples replace Kik1 --wav mykick.mp3 -o out/136.custom
uv run zoom-rhythm pack --rhythm out/129.custom --samples out/136.custom -o out/updater.exe
```

GUI: open **Change drum sounds**, select a slot, drop your audio file on the box (or click to browse).

## Commands

```text
zoom-rhythm gui
zoom-rhythm project init [-o out/project.json] [--gp FILE] [--metro7]
zoom-rhythm project validate PROJECT.json
zoom-rhythm project apply PROJECT.json [--dry-run] [--no-pack]
zoom-rhythm dump-headers [129] [-o out.json]
zoom-rhythm dump-events  [129] [--name PATTERN] [-o out.json]
zoom-rhythm list-patterns [129]
zoom-rhythm extract-samples [136] [-o out/samples]
zoom-rhythm play PATTERN [--bpm 100] [--wav out.wav] [--no-play]
zoom-rhythm patch-metro7 [129] [-o out/129.metro7] [--header-only]
zoom-rhythm synth-metro  [--beats 7] [--bars 1|2]
zoom-rhythm pack --rhythm out/129.metro7 [-o out/updater_metro7.exe]
             [--pedal ID] [--boot out/139.custom] [--dry-run]
zoom-rhythm ports
zoom-rhythm info [--midiskip N]
zoom-rhythm flash --rhythm out/129.metro7 [--pedal ID] [--dry-run] [--no-bridge]
zoom-rhythm recover [--pedal ID] [--dry-run] [--no-bridge]
zoom-rhythm wine-bridge [--pedal ID] [--bytes-per-sec 8000]
zoom-rhythm patch-boot [--label TEXT] [-o out/139.custom]
zoom-rhythm check-boot [139]
zoom-rhythm import-gp --gp FILE [--bar 7] [-o out/bar.json]
zoom-rhythm create-rhythm --gp FILE [--bar 7] [--name Balatro7] [--replace HipHop]
zoom-rhythm samples list|preview|validate|replace …
zoom-rhythm sequencer export [--grid FILE] [--rhythm]
zoom-rhythm safe-targets
zoom-rhythm hazards
```

`play` renders firmware samples from `BIN/136` mixed with pattern timing from `BIN/129`, writes a WAV, and plays it via `aplay`/`paplay`/`ffplay` if available.

- **Metro*** patterns: exact quarter-note click grid from the time signature
- **Grooves** (8Beats, HipHop, …): best-effort event decode (instrument mapping is heuristic until the event format is fully RE’d)

## Background

Prior art:

- [Barsik-Barbosik/Zoom-Firmware-Editor](https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor) — unpack/repack effects; drum pattern editor still TODO
- [Issue #17](https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17) — pattern header layout; time-sig byte; event pointer experiments

On Four-series v2.00 the header table starts at offset **407304**. Setting the time-signature numerator to `0x07` is known to show **7** on the device UI. Looper length should then sync to that meter when the rhythm is enabled.

## Pack / flash / recover (Linux)

Community tools already cover **effects** over SysEx ([mungewell/zoom-zt2](https://github.com/mungewell/zoom-zt2)). They do **not** flash the system rhythm blob (`BIN/129`). Zoom’s official path is still the Windows updater in **FIRMWARE UPDATE** boot mode.

This toolkit therefore:

1. **Packs** a patched `129` into the stock updater PE (same-size resource replace via `pefile`)
2. **Flashes** by launching that EXE under **Wine** with a **paced MIDI bridge** (Wine → virtual port → rawmidi → pedal)
3. **Recovers** the same way with the virgin stock updater
4. **Probes** a live pedal over USB-MIDI (`info` / `ports`) using the documented `52 00 6e` SysEx family

### Why the bridge

Wine’s ALSA MIDI driver finishes `midiOutLongMsg` before large SysEx actually reaches USB. Erase can succeed; then **data transmit timeout**. Pick **`zoom-rhythm Bridge`** for MIDI IN **and** OUT in the updater — not `ZOOM G Series` directly.

```bash
# Dry-run everything first
uv run zoom-rhythm pack --rhythm out/129.metro7 --dry-run
uv run zoom-rhythm flash --rhythm out/129.metro7 --dry-run
uv run zoom-rhythm recover --dry-run
uv run zoom-rhythm ports
uv run zoom-rhythm info            # pedal ON in normal mode

# Real pack (writes out/updater_metro7.exe)
uv run zoom-rhythm pack --rhythm out/129.metro7 -o out/updater_metro7.exe

# Flash: hold BOTH footswitches, plug USB → FIRMWARE UPDATE screen, then:
uv run zoom-rhythm flash --rhythm out/129.metro7
# In the updater UI: MIDI IN/OUT = "zoom-rhythm Bridge" → Execute

# Manual bridge (if you launch Wine yourself):
uv run zoom-rhythm wine-bridge
# other terminal: wine64 out/updater_….exe

# If anything goes wrong: same update mode, stock updater
uv run zoom-rhythm recover
```

Requires: `wine` or `wine64`, USB data cable, stock updater under `fw/extracted/`, and permission to open `/dev/snd/midiC*D*` (usually membership in `audio`).

Use `--no-bridge` only for debugging; direct Wine→ZOOM usually fails after erase.

## Custom rhythms from Guitar Pro

Event format (community RE): `(sample:4|volume:4), skiptime` with a 3-byte preamble, tick grid = 12 per quarter.

```bash
# Inspect bar 7 drums only
uv run zoom-rhythm import-gp --gp fixtures/balatro.gp --bar 7

# Dry-run then inject into BIN/129 (replaces HipHop slot → Balatro7 @ 7/4)
uv run zoom-rhythm create-rhythm --gp fixtures/balatro.gp --bar 7 --dry-run
uv run zoom-rhythm create-rhythm --gp fixtures/balatro.gp --bar 7 \
  --name Balatro7 --replace HipHop \
  -o out/129.balatro7 --json out/balatro7.json

# Preview with firmware samples
uv run zoom-rhythm play Balatro7 --rhythm out/129.balatro7 --bpm 120 --wav out/balatro7.wav

# Pack for flashing (you run flash)
uv run zoom-rhythm pack --rhythm out/129.balatro7 -o out/updater_balatro7.exe
uv run zoom-rhythm flash --rhythm out/129.balatro7 --packed-exe out/updater_balatro7.exe --dry-run
```

`--replace` must be a verified groove slot (`HipHop` / `Fusion` on v2.00). Check with:

```bash
uv run zoom-rhythm safe-targets
```

Avoid slots like `5/4 Grv` whose pointer maps into ASCII/code. Pass `--force` only if you know what you are doing.

Stock grooves layer ambients (KikAmb/HHCAmb/SnrAmb); `create-rhythm` does this by default (`--no-ambients` to disable).

See [docs/hazards.md](docs/hazards.md) for community brick/crash modes (`zoom-rhythm hazards`).

## License / disclaimer

Unofficial research tools. Firmware blobs remain Zoom’s property. Use at your own risk.
