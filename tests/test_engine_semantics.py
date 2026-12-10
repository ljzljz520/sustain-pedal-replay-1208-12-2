"""Sustain engine semantics: lift time and real stop time are independent."""

from __future__ import annotations

import unittest

from pedal_viewer.engine import (
    DEFAULT_SAMPLE_RATE,
    SustainEngine,
    _frame_at_tick,
)
from pedal_viewer.material import build_rehearsal, encode_midi
from pedal_viewer.midi import MidiEvent, parse_file

PPQN = 480


def _events(messages: list[tuple[int, bytes]]) -> list[MidiEvent]:
    midi = encode_midi(PPQN, sorted(messages, key=lambda item: item[0]))
    _division, tracks = parse_file(midi)
    return [event for track in tracks for event in track]


def _run(messages: list[tuple[int, bytes]]) -> SustainEngine:
    engine = SustainEngine(PPQN)
    for event in _events(messages):
        engine.feed(event)
    return engine.finish()


def _note_on(tick: int, key: int, velocity: int = 90,
             channel: int = 0) -> tuple[int, bytes]:
    return tick, bytes([0x90 | channel, key, velocity])


def _note_off(tick: int, key: int, channel: int = 0) -> tuple[int, bytes]:
    return tick, bytes([0x80 | channel, key, 0])


def _pedal(tick: int, value: int, channel: int = 0) -> tuple[int, bytes]:
    return tick, bytes([0xB0 | channel, 64, value])


class SustainSemanticsTest(unittest.TestCase):
    def test_lift_without_pedal_stops_immediately(self) -> None:
        analysis = _run([
            _note_on(0, 60), _note_off(100, 60),
        ])
        note = analysis.notes[0]
        self.assertEqual(note.lift_tick, 100)
        self.assertEqual(note.stop_tick, 100)
        self.assertEqual(note.stop_reason, "lift")

    def test_pedal_holds_note_until_pedal_up(self) -> None:
        analysis = _run([
            _pedal(0, 127),
            _note_on(10, 60),
            _note_off(50, 60),
            _pedal(200, 0),
        ])
        note = analysis.notes[0]
        self.assertEqual(note.lift_tick, 50)
        self.assertEqual(note.stop_tick, 200)
        self.assertEqual(note.stop_reason, "pedal_up")
        self.assertEqual(analysis.stop_order, [note.note_id])

    def test_half_pedal_values_keep_held_notes(self) -> None:
        analysis = _run([
            _pedal(0, 127),
            _note_on(10, 60),
            _note_off(50, 60),
            _pedal(120, 64),    # still >= threshold
            _pedal(160, 63),    # crosses threshold -> release
        ])
        note = analysis.notes[0]
        self.assertEqual(note.stop_tick, 160)
        self.assertEqual(note.stop_reason, "pedal_up")

    def test_restrike_cuts_previous_sounding_note(self) -> None:
        analysis = _run([
            _pedal(0, 127),
            _note_on(10, 60, 100),
            _note_off(40, 60),
            _note_on(80, 60, 120),       # hard re-strike, pedal still down
            _note_off(120, 60),
            _pedal(200, 0),
        ])
        first, second = analysis.notes
        self.assertEqual(first.lift_tick, 40)
        self.assertEqual(first.stop_tick, 80)
        self.assertEqual(first.stop_reason, "restrike")
        self.assertEqual(second.lift_tick, 120)
        self.assertEqual(second.stop_tick, 200)
        self.assertEqual(second.stop_reason, "pedal_up")
        self.assertEqual(analysis.stop_order,
                         [first.note_id, second.note_id])

    def test_restrike_without_pedal_still_cuts_active_note(self) -> None:
        analysis = _run([
            _note_on(0, 60),
            _note_on(60, 60, 120),
            _note_off(90, 60),
        ])
        first, second = analysis.notes
        self.assertEqual(first.stop_tick, 60)
        self.assertEqual(first.stop_reason, "restrike")
        self.assertEqual(second.stop_tick, 90)

    def test_channels_keep_independent_pedals(self) -> None:
        analysis = _run([
            _pedal(0, 127, channel=0),
            _note_on(10, 60, channel=0),
            _note_off(50, 60, channel=0),
            _note_on(10, 60, channel=1),
            _note_off(50, 60, channel=1),
            _pedal(180, 0, channel=0),
        ])
        ch0 = next(n for n in analysis.notes if n.channel == 0)
        ch1 = next(n for n in analysis.notes if n.channel == 1)
        self.assertEqual(ch0.stop_tick, 180)
        self.assertEqual(ch1.stop_tick, 50)  # no pedal on channel 1

    def test_stop_order_chronological_with_tie_break(self) -> None:
        analysis = _run([
            _pedal(0, 127),
            _note_on(0, 60),
            _note_on(0, 72),
            _note_off(10, 60),
            _note_off(20, 72),
            _pedal(300, 0),
        ])
        ordered = [analysis.notes[note_id].key
                   for note_id in analysis.stop_order]
        self.assertEqual(ordered, [60, 72])
        self.assertEqual(analysis.stop_order, [0, 1])

    def test_unfinished_notes_close_at_end_of_take(self) -> None:
        analysis = _run([
            _pedal(0, 127),
            _note_on(0, 60),
            _note_off(40, 60),
        ])
        note = analysis.notes[0]
        self.assertEqual(note.stop_reason, "end_of_take")
        self.assertEqual(note.stop_tick, analysis.end_tick)

    def test_rehearsal_contains_twelve_pedal_cycles_and_restrikes(
            self) -> None:
        midi, description = build_rehearsal()
        from pedal_viewer.pipeline import analyze_reference
        result = analyze_reference(midi)
        releases = 0
        per_channel: dict[int, bool] = {}
        for point in result.pedal:
            was_down = per_channel.get(point.channel, False)
            if was_down and not point.down:
                releases += 1
            per_channel[point.channel] = point.down
        self.assertEqual(releases, 24)
        reasons = {n.stop_reason for n in result.notes}
        self.assertIn("pedal_up", reasons)
        self.assertIn("restrike", reasons)
        # Every held note must stop at or after the finger lifted.
        for note in result.notes:
            self.assertLessEqual(note.lift_tick, note.stop_tick)
        self.assertEqual(description["pedal_cycles"], 12)


class TimingPrecisionTest(unittest.TestCase):
    def test_frame_within_one_sample_of_exact_position(self) -> None:
        ppqn = 480
        rate = DEFAULT_SAMPLE_RATE
        tempo_map = [(0, 500_000), (10_000, 750_000)]
        for tick in range(0, 20_001, 37):
            frame = _frame_at_tick(tempo_map, ppqn, rate, tick)
            exact = _exact_frame(tempo_map, ppqn, rate, tick)
            self.assertLessEqual(abs(frame - exact), 1.0,
                                 f"tick {tick} off by {abs(frame - exact)}")

    def test_frames_are_monotonic_across_tempo_change(self) -> None:
        ppqn = 480
        rate = DEFAULT_SAMPLE_RATE
        tempo_map = [(0, 500_000), (5_000, 750_000)]
        previous = -1
        for tick in range(0, 12_000):
            frame = _frame_at_tick(tempo_map, ppqn, rate, tick)
            self.assertGreaterEqual(frame, previous)
            previous = frame

    def test_rehearsal_stop_frames_match_source_tick_within_one_sample(
            self) -> None:
        from pedal_viewer.pipeline import analyze_reference
        midi, _ = build_rehearsal()
        analysis = analyze_reference(midi)
        for note in analysis.notes:
            exact = _exact_frame(analysis.tempo_map, analysis.division,
                                 analysis.sample_rate, note.stop_tick)
            self.assertLessEqual(
                abs(analysis.frame_at(note.stop_tick) - exact), 1.0)


def _exact_frame(tempo_map, division, sample_rate, tick: int) -> float:
    base_tick, base_uspqn = tempo_map[0]
    accumulated = 0.0
    for seg_tick, seg_uspqn in tempo_map[1:]:
        if seg_tick > tick:
            break
        accumulated += ((seg_tick - base_tick) * seg_uspqn
                        / (division * 1_000_000)) * sample_rate
        base_tick, base_uspqn = seg_tick, seg_uspqn
    accumulated += ((tick - base_tick) * base_uspqn
                    / (division * 1_000_000)) * sample_rate
    return accumulated


if __name__ == "__main__":
    unittest.main()
