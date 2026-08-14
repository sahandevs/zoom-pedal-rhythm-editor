# Zoom Four-series rhythm format notes

Source: community RE in
[Zoom-Firmware-Editor#17](https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17)
plus local analysis of **B1X Four v2.00** `BIN/129`.

## Where the data lives

Windows updater EXE embeds PE resources. Rhythm code/data is:

```text
BIN/129/<lang>   (~493 KiB on B1X Four v2.00)
```

Extract on Linux with `scripts/extract_129.sh` (uses `pefile`).

## Pattern header (124 bytes)

Table starts at file offset **407304** on Four-series v2.00 (`Dummy` is first).

| Offset | Size | Field |
|--------|------|-------|
| 0 | 9 | Name (NUL-padded ASCII) |
| 9 | 9×12 | Sample slot filenames |
| 117 | 1 | Time signature numerator (`05` = 5/4, `07` = 7/4) |
| 118 | 1 | Time signature denominator |
| 119 | 1 | Number of bars/measures |
| 120 | 3 | Event / index into event data (LE u24) |
| 123 | 1 | Terminator `C0` |

Slot 9 is typically `Click.raw` for metronome patterns.

Changing the numerator to `0x07` was observed in community tests to show **7** on the device UI. The **`bars`** byte must match the pattern loop: stock grooves always have `decoded_ticks == bars × beats × 12`. Multi-bar **7/4** imports (e.g. Balatro7 bars 7–10) use **`bars=4`** and **`length_ticks=336`** so the pedal plays all four bars once per cycle. Looper pre-count may still show **7** but audibly count fewer beats — use looper **×7** quarter-note length and/or **Metro7** if pre-roll matters.

## Event pointers

For many groove patterns (e.g. HipHop, 8Beats*):

```text
file_offset = pointer_u24 - load_base
```

On Four-series v2.00 the constant is `1_097_850` (`LOAD_BASE_V200` in code). Prefer
`compute_load_base(data)` which derives the base from the header table when possible.
The older community figure `1097708` is close but not what this toolkit uses.

Tracker-like streams are byte pairs ending in `xx F0` where `xx ∈ {03,04,06,08,0C}`.

**Caveat:** Metro3/4/5 pointers do **not** land on clean tracker streams with this base (they hit mixed DSP/string regions). Meter for metros is still controlled by the header time-signature field.

## Compact metro click train

A single compact click stream exists near offset `479544`:

```text
00 19 00 5f (0c 19)×4 00 5f (0c 19)×3 0c f0
```

`zoom-rhythm patch-metro7` can rewrite this region with a 7-beat / 1-bar synthesis that fits in the same byte budget, and sets the Metro7 header to `7/4` with `bars=1`.

Ownership of that stream (which pattern header points at it) is not fully settled — treat event rewrite as experimental; `--header-only` is the conservative path.

## Groove event stream (custom rhythms)

Community decoder (`decode_patterns.py` / [issue #17](https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17)):

```text
config1  config2  0x00
(sample:4 | volume:4)  skiptime   # repeated until
0xF0
```

* `sample` is **1-based** kit slot (1..9)
* `volume` is 0..15
* `skiptime` advances the tick cursor *after* the hit (`0` = chord)
* 12 ticks = 1 quarter note

On **B1X Four v2.00**, only a few slots both use this layout *and* have
`decoded_ticks == bars * beats * 12`. Verified safe `--replace` targets:

* `HipHop` (96 ticks, config `00 00`)
* `Fusion` (96 ticks)

Many other headers’ u24 pointers land on ASCII/code or truncated streams —
do not overwrite those (tool rejects unless `--force`).

**Injection rule:** overlay the new blob at the start of the slot; **wipe**
any remaining stock event bytes before the neighbor’s trailing ``xx F0``
marker (otherwise shorter patterns leave old hits audible). Do not overwrite
the final ``xx F0`` — the next pattern’s pointer may aim at it.
`xx F0` end marker (HipHop → JazzFunk).

**Undefined samples crash boot** (community warning). Kit names must exist in `BIN/136`.

## Drum samples (`BIN/136`) — not per-pattern WAV

Zoom Firmware Editor replaces **global** drum samples in resource `BIN/136`
(16-bit mono 44.1 kHz `.raw` files: Kik1, HHC, Snr1, …). Pattern headers only
**name** which slots use which `.raw` file. Changing rhythm **timing** is entirely
in `BIN/129` event bytes — you do **not** need to update a WAV per groove unless
you are swapping/replacing sample **sounds** themselves.

## Patching strategy (Metro7)

1. Rename `Metro5` → `Metro7`
2. Set time signature to `07 04`
3. Optionally rewrite the compact click train
4. Keep sample slots and pointer bytes unchanged
5. Preserve total `129` file size (in-place edits only)

## Flashing

This toolkit packs a patched `BIN/129` (and optional `136` / `139`) back into
**your pedal’s** stock Windows updater, then launches it:

```bash
uv run zoom-rhythm pack --rhythm out/129.custom -o out/updater.exe
# optional: --pedal b1x-four|g1-four|… when several models’ updaters are present
uv run zoom-rhythm flash --rhythm out/129.custom [--pedal b1x-four]
# recovery: virgin stock updater
uv run zoom-rhythm recover [--pedal b1x-four]
```

On Linux, `flash` / `recover` start the paced `zoom-rhythm Bridge` by default.
Keep a virgin copy of the official updater forever. Unofficial firmware can brick
the unit — proceed at your own risk.
