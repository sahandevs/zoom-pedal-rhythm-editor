# Community brick / crash modes (and how this toolkit responds)

Unofficial Zoom firmware work has a real history of soft-bricks and boot
crashes. This file summarizes failure modes found on GitHub / forums, and what
`zoom-rhythm` does about each.

## Fatal / boot crash

### Undefined drum sample names

- **Report:** [Zoom-Firmware-Editor#17](https://github.com/Barsik-Barbosik/Zoom-Firmware-Editor/issues/17)
  — *“Be aware that the device will probably crash while booting if a pattern
  string is injected that requires undefined samples.”*
- **Mechanism:** Pattern header lists up to 9 `*.raw` names; missing files in
  `BIN/136` break boot of the rhythm subsystem.
- **Tooling:** `create-rhythm` preflight requires `BIN/136` and rejects unknown
  kit names. `zoom-rhythm hazards` documents this.

### Overwriting code inside `BIN/129`

- **Report:** same issue #17 — `129` holds patterns **and** looper/rhythm code;
  event data is interleaved with non-pattern bytes. Expanding or zero-filling a
  slot can smash neighbors or code.
- **Tooling:** only verified replace slots (`HipHop`, `Fusion` on Four-series
  v2.00); overlay without wiping the stock tail; refuse ASCII pointers; refuse
  size changes; integrity check that neighbor `xx F0` markers stay intact.

## Danger / hard brick risk

### Interrupted firmware update

- **Report:** [zoom-zt2#109](https://github.com/mungewell/zoom-zt2/issues/109)
  — G1X Four stuck mid-update / timeout, then won’t turn on. Device inquiry may
  show a zero/faulty identity byte.
- **Official recovery:** hold **both** footswitches, plug USB → **FIRMWARE
  UPDATE** screen → run virgin stock updater again (Zoom manuals: do not
  disconnect mid-update; retry from the start if it fails).
- **Tooling:** flash/recover print this recovery path; warn never to unplug
  before Complete; `zoom-rhythm recover` launches stock updater only.

### Wrong-model firmware

- **Report:** [zoom-zt2#18](https://github.com/mungewell/zoom-zt2/issues/18) —
  cross-flashing G1 ↔ G1X images caused preset errors / incomplete boots.
- **Tooling:** pack into the stock updater for **your exact model** (G1, G1X,
  B1, or B1X Four). Pass `--pedal <id>` when several updaters are present.
  Cross-model flashes can brick the unit.

## Soft failures / confusion

### Factory reset ≠ firmware restore

Factory / all-initialize restores patches/settings, **not** a corrupted system
`BIN/129`. Only a stock reflash recovers that.

### zoom-zt2 is not a system flasher

[zoom-zt2](https://github.com/mungewell/zoom-zt2) does SysEx effect/file
transfer in normal mode. It does **not** rewrite `BIN/129`. Rhythm changes need
the official updater (Wine on Linux) in FIRMWARE UPDATE mode.

### Wine direct MIDI timeout

Wine’s ALSA driver completes large `midiOutLongMsg` before USB SysEx drains.
Erase can work; bulk write then **data transmit timeout**. Disabling winepulse
does not fix it.

**Tooling:** `flash` / `recover` start a paced bridge by default. In the updater
UI choose **`zoom-rhythm Bridge`** for MIDI IN and OUT (not `ZOOM G Series`).
Or run `zoom-rhythm wine-bridge` and launch Wine yourself. Prefer real Windows
if the bridge still fails.

### Effects / CMN_DRV freezes (out of scope)

Missing shared modules when injecting guitar/bass effects can freeze pedals
(Firmware Editor README / issue #11). This toolkit does not modify effects.

## Recovery checklist

```text
1. Power off
2. Hold BOTH footswitches, plug USB → FIRMWARE UPDATE
3. Close Guitar Lab / other Zoom MIDI apps
4. zoom-rhythm recover   # starts paced bridge + virgin stock updater
5. MIDI IN/OUT = "zoom-rhythm Bridge" → Execute → wait for Complete (do not unplug)
6. Unplug, power-cycle; retry stock flash once if still dead
```

Keep the official updater zip for **your** pedal model forever.

## Commands

```bash
uv run zoom-rhythm hazards
uv run zoom-rhythm create-rhythm --gp … --dry-run   # preflight + blockers
uv run zoom-rhythm flash --rhythm out/129.balatro7 --dry-run
uv run zoom-rhythm recover --dry-run
```
