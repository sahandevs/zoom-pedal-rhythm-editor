"""Guitar Pro 7+ (.gp / score.gpif) drum-bar importer."""

from __future__ import annotations

import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from zoom_rhythm.pattern_codec import TICKS_PER_QUARTER

NOTE_DUR_QUARTERS: dict[str, float] = {
    "Whole": 4.0,
    "Half": 2.0,
    "Quarter": 1.0,
    "Eighth": 0.5,
    "16th": 0.25,
    "ThirtySecond": 0.125,
    "32nd": 0.125,
    "64th": 0.0625,
}

# General MIDI percussion → Zoom kit sample filenames
GM_TO_ZOOM: dict[int, str] = {
    35: "Kik2.raw",
    36: "Kik1.raw",
    37: "Rim.raw",
    38: "Snr1.raw",
    39: "Clap.raw",
    40: "Snr2.raw",
    41: "TomF.raw",
    42: "HHC.raw",
    43: "TomF.raw",
    44: "HHF.raw",
    45: "TomL.raw",
    46: "HHO.raw",
    47: "TomL.raw",
    48: "TomH.raw",
    49: "HHO.raw",  # crash → open hat (no Crash.raw on B1X Four)
    51: "Ride.raw",
    52: "HHO.raw",
    53: "Ride.raw",
    55: "HHO.raw",
    57: "HHO.raw",
}


@dataclass(frozen=True)
class GpHit:
    tick: int
    midi: int
    name: str
    sample: str
    velocity: float  # 0..1
    articulation: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GpBar:
    bar_number: int  # 1-based
    time_num: int
    time_den: int
    track: str
    hits: list[GpHit]
    length_ticks: int
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "bar_number": self.bar_number,
            "time_sig": f"{self.time_num}/{self.time_den}",
            "time_num": self.time_num,
            "time_den": self.time_den,
            "track": self.track,
            "length_ticks": self.length_ticks,
            "source": self.source,
            "hits": [h.to_dict() for h in self.hits],
        }


def _text(el: ET.Element | None) -> str:
    if el is None or el.text is None:
        return ""
    return el.text.strip()


def _load_gpif(path: Path) -> ET.Element:
    path = path.expanduser().resolve()
    if path.suffix.lower() == ".gpif":
        return ET.parse(path).getroot()
    if path.suffix.lower() == ".gp" or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            with zf.open("Content/score.gpif") as fh:
                return ET.parse(fh).getroot()
    raise ValueError(f"not a Guitar Pro .gp / .gpif file: {path}")


def _note_duration(rhythm: ET.Element | None) -> float:
    if rhythm is None:
        return 0.0
    nv = rhythm.findtext("NoteValue") or "Quarter"
    dur = NOTE_DUR_QUARTERS.get(nv, 0.0)
    dots_el = rhythm.find("AugmentationDot")
    if dots_el is not None:
        dots = int(dots_el.text or "1")
        dur *= 2 - 0.5**dots
    pt = rhythm.find("PrimaryTuplet")
    if pt is not None:
        num = int(pt.get("num") or pt.findtext("Num") or 3)
        den = int(pt.get("den") or pt.findtext("Den") or 2)
        dur *= den / num
    return dur


def _midi_of(note: ET.Element) -> int | None:
    for prop in note.findall("Properties/Property"):
        if prop.get("name") == "Midi":
            raw = prop.findtext("Number") or prop.findtext("F") or prop.findtext("I")
            if raw is not None and raw.strip().isdigit():
                return int(raw.strip())
    # Fallback: OutputMidiNumber via articulation table is handled by caller.
    return None


def _dynamic_velocity(dyn: str | None) -> float:
    table = {
        "PPP": 0.2,
        "PP": 0.3,
        "P": 0.4,
        "MP": 0.55,
        "MF": 0.7,
        "F": 0.85,
        "FF": 0.95,
        "FFF": 1.0,
    }
    if not dyn:
        return 0.85
    return table.get(dyn.upper(), 0.85)


def _articulation_midi_map(track: ET.Element) -> dict[int, tuple[str, int]]:
    """Map InstrumentArticulation id → (name, output MIDI)."""
    out: dict[int, tuple[str, int]] = {}
    arts = list(track.findall(".//Articulations/Articulation"))
    for i, art in enumerate(arts):
        name = _text(art.find("Name")) or f"art{i}"
        midi_s = art.findtext("OutputMidiNumber") or art.findtext("InputMidiNumbers")
        midi = int(midi_s.split()[0]) if midi_s and midi_s.strip()[:1].isdigit() else 0
        out[i] = (name, midi)
    return out


def extract_drum_bar(
    path: Path,
    bar_number: int = 7,
    *,
    track_name: str | None = None,
) -> GpBar:
    """Extract one master bar from the Drums track of a .gp file."""
    if bar_number < 1:
        raise ValueError("bar_number is 1-based")
    root = _load_gpif(path)
    master_bars = root.findall(".//MasterBars/MasterBar")
    if bar_number > len(master_bars):
        raise ValueError(f"bar {bar_number} out of range (score has {len(master_bars)})")

    tracks = root.findall(".//Tracks/Track")
    track_idx = None
    for i, t in enumerate(tracks):
        name = _text(t.find("Name"))
        if track_name:
            if name.lower() == track_name.lower():
                track_idx = i
                break
        elif "drum" in name.lower():
            track_idx = i
            break
    if track_idx is None:
        raise ValueError("no Drums track found (pass --track)")

    track = tracks[track_idx]
    art_map = _articulation_midi_map(track)

    mb = master_bars[bar_number - 1]
    time_s = mb.findtext("Time") or "4/4"
    time_num, time_den = (int(x) for x in time_s.split("/", 1))
    bar_ids = (mb.findtext("Bars") or "").split()
    if track_idx >= len(bar_ids):
        raise ValueError("master bar has no bar id for drums track")
    drums_bar_id = bar_ids[track_idx]

    bars_by_id = {b.get("id"): b for b in root.findall(".//Bars/Bar")}
    voices_by_id = {v.get("id"): v for v in root.findall(".//Voices/Voice")}
    beats_by_id = {b.get("id"): b for b in root.findall(".//Beats/Beat")}
    notes_by_id = {n.get("id"): n for n in root.findall(".//Notes/Note")}
    rhythms_by_id = {r.get("id"): r for r in root.findall(".//Rhythms/Rhythm")}

    bar = bars_by_id[drums_bar_id]
    voice_ids = [v for v in (bar.findtext("Voices") or "").split() if v and v != "-1"]

    hits: list[GpHit] = []
    for vid in voice_ids:
        voice = voices_by_id[vid]
        beat_ids = (voice.findtext("Beats") or "").split()
        pos_q = 0.0
        for bid in beat_ids:
            beat = beats_by_id[bid]
            rh = beat.find("Rhythm")
            rid = rh.get("ref") if rh is not None else None
            rhythm = rhythms_by_id.get(rid) if rid else None
            dur = _note_duration(rhythm)
            dyn = beat.findtext("Dynamic")
            note_ids = (beat.findtext("Notes") or "").split()
            for nid in note_ids:
                if not nid:
                    continue
                note = notes_by_id[nid]
                art_s = note.findtext("InstrumentArticulation")
                art_i = int(art_s) if art_s and art_s.isdigit() else None
                midi = _midi_of(note)
                name = f"midi{midi}" if midi else "unknown"
                if art_i is not None and art_i in art_map:
                    name, art_midi = art_map[art_i]
                    if midi is None:
                        midi = art_midi
                if midi is None:
                    continue
                sample = GM_TO_ZOOM.get(midi, "Click.raw")
                tick = int(round(pos_q * TICKS_PER_QUARTER))
                hits.append(
                    GpHit(
                        tick=tick,
                        midi=midi,
                        name=name,
                        sample=sample,
                        velocity=_dynamic_velocity(dyn),
                        articulation=art_i,
                    )
                )
            pos_q += dur

    length_ticks = time_num * TICKS_PER_QUARTER * (4 // time_den if time_den in (1, 2, 4, 8) else 1)
    # For X/4, length = X quarters.
    if time_den == 4:
        length_ticks = time_num * TICKS_PER_QUARTER
    elif time_den == 8:
        length_ticks = time_num * (TICKS_PER_QUARTER // 2)

    hits_sorted = sorted(hits, key=lambda h: (h.tick, h.midi))
    return GpBar(
        bar_number=bar_number,
        time_num=time_num,
        time_den=time_den,
        track=_text(track.find("Name")) or "Drums",
        hits=hits_sorted,
        length_ticks=length_ticks,
        source=str(path),
    )


def extract_drum_bars(
    path: Path,
    bar_numbers: list[int],
    *,
    track_name: str | None = None,
) -> list[GpBar]:
    """Extract consecutive master bars from the Drums track."""
    if not bar_numbers:
        raise ValueError("bar_numbers must not be empty")
    bars = [extract_drum_bar(path, n, track_name=track_name) for n in bar_numbers]
    sigs = {(b.time_num, b.time_den) for b in bars}
    if len(sigs) != 1:
        raise ValueError(f"bar range mixes time signatures: {sorted(sigs)}")
    return bars
