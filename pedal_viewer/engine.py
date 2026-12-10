"""Sustain-pedal semantics.

A note has two distinct end times:

* ``lift_tick`` - when the finger physically leaves the key (note-off);
* ``stop_tick`` - when the string actually stops vibrating, which is the
  next pedal-up after the lift, a same-key re-attack, or end of take.

The engine is purely incremental: feed it :class:`~pedal_viewer.midi.MidiEvent`
objects one by one and the result cannot depend on how the bytes were read.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .midi import MidiEvent

PEDAL_CC = 64
PEDAL_THRESHOLD = 64
DEFAULT_SAMPLE_RATE = 48_000


@dataclass(slots=True)
class NoteRecord:
    channel: int
    key: int
    velocity: int
    start_tick: int
    lift_tick: int | None = None
    stop_tick: int | None = None
    stop_reason: str = ""
    note_id: int = 0

    def as_dict(self, frames_at) -> dict:
        return {
            "id": self.note_id,
            "channel": self.channel,
            "key": self.key,
            "velocity": self.velocity,
            "start_tick": self.start_tick,
            "lift_tick": self.lift_tick,
            "stop_tick": self.stop_tick,
            "stop_reason": self.stop_reason,
            "start_frame": frames_at(self.start_tick),
            "lift_frame": (frames_at(self.lift_tick)
                           if self.lift_tick is not None else None),
            "stop_frame": (frames_at(self.stop_tick)
                           if self.stop_tick is not None else None),
        }


@dataclass(slots=True)
class PedalPoint:
    channel: int
    tick: int
    value: int
    down: bool


@dataclass(slots=True)
class Analysis:
    division: int
    sample_rate: int
    notes: list[NoteRecord]
    pedal: list[PedalPoint]
    tempo_map: list[tuple[int, int]]
    end_tick: int
    stop_order: list[int] = field(default_factory=list)

    def frame_at(self, tick: int) -> int:
        return _frame_at_tick(self.tempo_map, self.division,
                              self.sample_rate, tick)

    def as_dict(self) -> dict:
        return {
            "division": self.division,
            "sample_rate": self.sample_rate,
            "end_tick": self.end_tick,
            "end_frame": self.frame_at(self.end_tick),
            "tempo_map": [
                {"tick": tick, "us_per_quarter": uspqn,
                 "frame": self.frame_at(tick)}
                for tick, uspqn in self.tempo_map
            ],
            "pedal": [
                {"channel": p.channel, "tick": p.tick, "value": p.value,
                 "down": p.down, "frame": self.frame_at(p.tick)}
                for p in self.pedal
            ],
            "notes": [n.as_dict(self.frame_at) for n in self.notes],
            "stop_order": list(self.stop_order),
        }


def _frame_at_tick(tempo_map: list[tuple[int, int]], division: int,
                   sample_rate: int, tick: int) -> int:
    """Convert a tick to a sample frame using the active tempo segment.

    Each segment contributes an integer frame count (round half up) and the
    segment bases are pre-summed, so frames are monotonic and every tick
    lands within one sample period of the exact fractional position.
    """
    base_tick, base_uspqn = tempo_map[0]
    base_frame = 0
    for seg_tick, seg_uspqn in tempo_map[1:]:
        if seg_tick > tick:
            break
        exact = (seg_tick - base_tick) * seg_uspqn * sample_rate
        base_frame += (exact + division * 1_000_000 // 2) // \
            (division * 1_000_000)
        base_tick, base_uspqn = seg_tick, seg_uspqn
    exact = (tick - base_tick) * base_uspqn * sample_rate
    offset = (exact + division * 1_000_000 // 2) // \
        (division * 1_000_000)
    return base_frame + offset


class SustainEngine:
    def __init__(self, division: int,
                 sample_rate: int = DEFAULT_SAMPLE_RATE) -> None:
        self.division = division
        self.sample_rate = sample_rate
        self._notes: list[NoteRecord] = []
        self._active: dict[tuple[int, int], NoteRecord] = {}
        self._sustained: dict[int, list[NoteRecord]] = {}
        self._pedal_down: dict[int, bool] = {}
        self._pedal: list[PedalPoint] = []
        self._tempo: list[tuple[int, int]] = [(0, 500_000)]
        self._end_tick = 0
        self._next_id = 0

    def feed(self, event: MidiEvent) -> None:
        self._end_tick = max(self._end_tick, event.tick)
        status = event.status
        if status == 0xFF and event.data1 == 0x51:
            payload = event.raw
            # raw layout: meta type byte, VLQ length (always 3), 3 bytes
            uspqn = int.from_bytes(payload[-3:], "big")
            if event.tick > 0 or self._tempo[-1][0] != 0:
                self._tempo.append((event.tick, uspqn))
            else:
                self._tempo[0] = (0, uspqn)
            return
        if status in (0xFF, 0xF0, 0xF7):
            return

        high = status & 0xF0
        channel = status & 0x0F
        if high == 0xB0 and event.data1 == PEDAL_CC:
            was_down = self._pedal_down.get(channel, False)
            now_down = event.data2 >= PEDAL_THRESHOLD
            self._pedal.append(
                PedalPoint(channel, event.tick, event.data2, now_down))
            self._pedal_down[channel] = now_down
            if was_down and not now_down:
                self._release_pedal(channel, event.tick)
            return

        if high == 0x90 and event.data2 > 0:
            key = event.data1
            identity = (channel, key)
            previous = self._active.pop(identity, None)
            if previous is not None:
                previous.stop_tick = event.tick
                previous.stop_reason = "restrike"
                if previous.lift_tick is None:
                    previous.lift_tick = event.tick
            held = self._sustained.get(channel)
            if held:
                for idx, rec in enumerate(held):
                    if rec.key == key and rec.stop_tick is None:
                        rec.stop_tick = event.tick
                        rec.stop_reason = "restrike"
                        if rec.lift_tick is None:
                            rec.lift_tick = event.tick
                        del held[idx]
                        break
            rec = NoteRecord(channel, key, event.data2, event.tick,
                             note_id=self._next_id)
            self._next_id += 1
            self._notes.append(rec)
            self._active[identity] = rec
            return

        if high == 0x80 or (high == 0x90 and event.data2 == 0):
            key = event.data1
            rec = self._active.pop((channel, key), None)
            if rec is None:
                return
            rec.lift_tick = event.tick
            if self._pedal_down.get(channel, False):
                self._sustained.setdefault(channel, []).append(rec)
            else:
                rec.stop_tick = event.tick
                rec.stop_reason = "lift"

    def _release_pedal(self, channel: int, tick: int) -> None:
        bucket = self._sustained.pop(channel, None)
        if not bucket:
            return
        for rec in bucket:
            rec.stop_tick = tick
            rec.stop_reason = "pedal_up"

    def finish(self) -> Analysis:
        for rec in self._notes:
            if rec.stop_tick is None:
                rec.stop_tick = self._end_tick
                rec.stop_reason = "end_of_take"
                if rec.lift_tick is None:
                    rec.lift_tick = self._end_tick
        order = sorted(
            (rec for rec in self._notes if rec.stop_tick is not None),
            key=lambda rec: (rec.stop_tick, rec.note_id))
        return Analysis(
            division=self.division,
            sample_rate=self.sample_rate,
            notes=self._notes,
            pedal=self._pedal,
            tempo_map=sorted(self._tempo),
            end_tick=self._end_tick,
            stop_order=[rec.note_id for rec in order],
        )


def analyze_events(division: int, events: list[MidiEvent],
                   sample_rate: int = DEFAULT_SAMPLE_RATE) -> Analysis:
    engine = SustainEngine(division, sample_rate)
    for event in events:
        engine.feed(event)
    return engine.finish()


def analyze_bytes(data: bytes,
                  sample_rate: int = DEFAULT_SAMPLE_RATE) -> Analysis:
    from .midi import parse_file
    division, tracks = parse_file(data)
    engine = SustainEngine(division, sample_rate)
    flat = (event for track in tracks for event in track)
    for event in flat:
        engine.feed(event)
    return engine.finish()
