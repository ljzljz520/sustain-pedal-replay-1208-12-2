"""Streaming vs. whole-file parsing equivalence under every feed pattern."""

from __future__ import annotations

import random
import unittest

from pedal_viewer.material import build_rehearsal
from pedal_viewer.midi import StreamParser, parse_file
from pedal_viewer.pipeline import analyze_reference, analyze_stream

CHUNK_PATTERNS = [
    (1,),
    (2,),
    (7,),
    (255,),
    (4096,),
    (1, 1, 1, 64, 3, 4096, 2),
    (5, 13, 1, 1, 1, 257, 8),
]


def _parse_stream(data: bytes, pattern: tuple[int, ...]):
    parser = StreamParser()
    events = []
    pos = 0
    i = 0
    while pos < len(data):
        size = pattern[i % len(pattern)]
        events.extend(parser.feed(data[pos:pos + size]))
        pos += size
        i += 1
    return parser.finish()


class StreamingEquivalenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.midi, cls.description = build_rehearsal()
        cls.ref_division, cls.ref_tracks = parse_file(cls.midi)
        cls.ref_events = [event for track in cls.ref_tracks
                          for event in track]

    def test_reference_material_shape(self) -> None:
        self.assertEqual(self.ref_division, self.description["ppqn"])
        # Two channels, twelve press/release cycles on each. Channel 2 also
        # emits half-pedal CC64 values that stay above the release threshold.
        transitions_down = 0
        transitions_up = 0
        per_channel: dict[int, bool] = {}
        for event in self.ref_events:
            if (event.status & 0xF0) != 0xB0 or event.data1 != 64:
                continue
            channel = event.status & 0x0F
            now_down = event.data2 >= 64
            was_down = per_channel.get(channel, False)
            if now_down and not was_down:
                transitions_down += 1
            if not now_down and was_down:
                transitions_up += 1
            per_channel[channel] = now_down
        self.assertEqual(transitions_down, 24)
        self.assertEqual(transitions_up, 24)

    def test_every_chunk_pattern_matches_reference(self) -> None:
        for pattern in CHUNK_PATTERNS:
            with self.subTest(pattern=pattern):
                division, tracks = _parse_stream(self.midi, pattern)
                self.assertEqual(division, self.ref_division)
                streamed = [event for track in tracks for event in track]
                self.assertEqual(streamed, self.ref_events)

    def test_random_feeds_match_reference(self) -> None:
        rng = random.Random(99)
        for trial in range(40):
            pattern = tuple(rng.randint(1, 300)
                            for _ in range(rng.randint(1, 6)))
            with self.subTest(trial=trial, pattern=pattern):
                division, tracks = _parse_stream(self.midi, pattern)
                streamed = [event for track in tracks for event in track]
                self.assertEqual(division, self.ref_division)
                self.assertEqual(streamed, self.ref_events)

    def test_byte_by_byte_is_identical_to_whole_file(self) -> None:
        parser = StreamParser()
        collected = []
        for byte in self.midi:
            collected.extend(parser.feed(bytes([byte])))
        division, tracks = parser.finish()
        self.assertEqual(collected, self.ref_events)
        self.assertEqual(
            [event for track in tracks for event in track],
            self.ref_events)

    def test_engine_output_identical_across_feeds(self) -> None:
        reference = analyze_reference(self.midi)
        signature = [(n.note_id, n.channel, n.key, n.lift_tick,
                      n.stop_tick, n.stop_reason) for n in reference.notes]
        for pattern in CHUNK_PATTERNS:
            with self.subTest(pattern=pattern):
                analysis = analyze_stream(self.midi, pattern)
                streamed_sig = [(n.note_id, n.channel, n.key, n.lift_tick,
                                 n.stop_tick, n.stop_reason)
                                for n in analysis.notes]
                self.assertEqual(streamed_sig, signature)
                self.assertEqual(analysis.stop_order,
                                 reference.stop_order)

    def test_truncated_stream_is_rejected(self) -> None:
        parser = StreamParser()
        parser.feed(self.midi[: len(self.midi) // 2])
        with self.assertRaises(ValueError):
            parser.finish()


if __name__ == "__main__":
    unittest.main()
