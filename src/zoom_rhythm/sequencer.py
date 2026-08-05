"""Step-sequencer pattern editor (drum-machine style)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from zoom_rhythm.custom import DEFAULT_KIT, CustomRhythm
from zoom_rhythm.headers import PatternHeader
from zoom_rhythm.pattern_codec import (
    TICKS_PER_QUARTER,
    PatternHit,
    decode_pattern_events,
    expected_length_ticks,
)


@dataclass
class StepPattern:
    """Grid-based groove: rows = kit slots (1..9), columns = steps."""

    name: str = "Custom1"
    time_num: int = 4
    time_den: int = 4
    bars: int = 1
    steps_per_beat: int = 4  # 4 = 16ths, 2 = 8ths, 1 = quarters
    kit: list[str] = field(default_factory=lambda: list(DEFAULT_KIT))
    hits: dict[str, int] = field(default_factory=dict)

    @property
    def steps_per_bar(self) -> int:
        if self.time_den == 4:
            return self.time_num * self.steps_per_beat
        if self.time_den == 8:
            return self.time_num * max(1, self.steps_per_beat // 2)
        return self.time_num * self.steps_per_beat

    @property
    def steps_total(self) -> int:
        return self.steps_per_bar * self.bars

    @property
    def ticks_per_step(self) -> int:
        if self.steps_per_beat < 1:
            raise ValueError("steps_per_beat must be >= 1")
        return max(1, TICKS_PER_QUARTER // self.steps_per_beat)

    def step_tick(self, step: int) -> int:
        return step * self.ticks_per_step

    def set_hit(self, step: int, slot: int, volume: int) -> None:
        if not 1 <= slot <= 9:
            raise ValueError("slot must be 1..9")
        key = f"{step}:{slot}"
        if volume <= 0:
            self.hits.pop(key, None)
        else:
            self.hits[key] = max(1, min(15, volume))

    def get_hit(self, step: int, slot: int) -> int:
        return self.hits.get(f"{step}:{slot}", 0)

    def toggle_hit(self, step: int, slot: int) -> int:
        """Cycle off → normal (12) → accent (15) → off."""
        cur = self.get_hit(step, slot)
        if cur == 0:
            nxt = 12
        elif cur < 15:
            nxt = 15
        else:
            nxt = 0
        self.set_hit(step, slot, nxt)
        return nxt

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_decoded(
        cls,
        *,
        name: str,
        time_num: int,
        time_den: int,
        bars: int,
        kit: list[str],
        hits: list[PatternHit],
        steps_per_beat: int = 4,
    ) -> StepPattern:
        """Build a step grid from decoded groove hits (snaps ticks to steps)."""
        pattern = cls(
            name=name,
            time_num=time_num,
            time_den=time_den,
            bars=bars,
            steps_per_beat=steps_per_beat,
        )
        kit_out = list(kit)
        while len(kit_out) < 9:
            kit_out.append("")
        pattern.kit = kit_out[:9]
        tps = pattern.ticks_per_step
        steps_total = pattern.steps_total
        for hit in hits:
            if not 1 <= hit.sample <= 9:
                continue
            step = round(hit.tick / tps)
            if 0 <= step < steps_total:
                pattern.set_hit(step, hit.sample, hit.volume)
        return pattern

    @classmethod
    def from_firmware_header(
        cls,
        data129: bytes,
        header: PatternHeader,
        *,
        time_num: int | None = None,
        time_den: int | None = None,
        bars: int | None = None,
        steps_per_beat: int = 4,
    ) -> StepPattern | None:
        """Load a stock groove into the beat grid when it uses the tracker codec."""
        from zoom_rhythm.events import extract_event_blob, looks_like_click_train

        blob = extract_event_blob(data129, header)
        if not blob.data or not blob.looks_like_tracker:
            return None
        if looks_like_click_train(blob.data):
            return None
        try:
            decoded = decode_pattern_events(blob.data, strict=False)
        except ValueError:
            return None
        kit = list(header.samples)
        while len(kit) < 9:
            kit.append("")
        return cls.from_decoded(
            name=header.name.strip() or "Custom1",
            time_num=time_num if time_num is not None else header.time_num,
            time_den=time_den if time_den is not None else header.time_den,
            bars=bars if bars is not None else header.bars,
            kit=kit[:9],
            hits=decoded.hits,
            steps_per_beat=steps_per_beat,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StepPattern:
        kit = list(data.get("kit") or DEFAULT_KIT)
        while len(kit) < 9:
            kit.append("")
        return cls(
            name=str(data.get("name", "Custom1")),
            time_num=int(data.get("time_num", 4)),
            time_den=int(data.get("time_den", 4)),
            bars=int(data.get("bars", 1)),
            steps_per_beat=int(data.get("steps_per_beat", 4)),
            kit=kit[:9],
            hits={str(k): int(v) for k, v in dict(data.get("hits", {})).items()},
        )

    def to_custom_rhythm(self) -> CustomRhythm:
        if len(self.name.encode("ascii")) > 8:
            raise ValueError("pattern name must be ≤ 8 ASCII chars")
        bar_len = expected_length_ticks(self.time_num, self.time_den, 1)
        length_ticks = bar_len * self.bars
        pattern_hits: list[PatternHit] = []
        for key, vol in self.hits.items():
            step_s, slot_s = key.split(":", 1)
            step = int(step_s)
            slot = int(slot_s)
            tick = self.step_tick(step)
            if tick >= length_ticks:
                continue
            pattern_hits.append(PatternHit(tick=tick, sample=slot, volume=vol))
        pattern_hits.sort(key=lambda h: (h.tick, h.sample))
        header_bars = self.bars
        if self.time_num == 7 and self.time_den == 4 and self.bars > 1:
            header_bars = min(self.bars, 4)
        return CustomRhythm(
            name=self.name,
            time_num=self.time_num,
            time_den=self.time_den,
            bars=header_bars,
            kit=list(self.kit),
            hits=pattern_hits,
            length_ticks=length_ticks,
            source={"sequencer": self.to_dict()},
        )

    def to_rhythm_json(self) -> dict[str, Any]:
        return self.to_custom_rhythm().to_dict()
