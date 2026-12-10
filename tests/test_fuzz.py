"""Fuzzing: random valid MIDI files, random chunking, random corruption."""

from __future__ import annotations

import random
import unittest

from pedal_viewer.material import encode_midi
from pedal_viewer.midi import StreamParser, encode_vlq, parse_file


def _random_message(rng: random.Random) -> bytes:
    kind = rng.randrange(6)
    channel = rng.randrange(16)
    if kind == 0:
        return bytes([0x90 | channel, rng.randrange(128),
                      rng.randrange(1, 128)])
    if kind == 1:
        return bytes([0x80 | channel, rng.randrange(128), 0])
    if kind == 2:
        return bytes([0xB0 | channel, 64, rng.randrange(128)])
    if kind == 3:
        return bytes([0xC0 | channel, rng.randrange(128)])
    if kind == 4:
        payload = bytes(rng.randrange(128) for _ in range(rng.randrange(1, 8)))
        return b"\xF0" + encode_vlq(len(payload) + 1) + payload + b"\xF7"
    payload = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 10)))
    return b"\xFF" + bytes([rng.choice((1, 3, 6))]) + encode_vlq(len(payload)) \
        + payload


def _random_midi(rng: random.Random, tracks: int) -> bytes:
    ppqn = rng.choice((96, 240, 480, 960))
    midi_format = 1 if tracks > 1 else 0
    header = (b"MThd" + (6).to_bytes(4, "big")
              + midi_format.to_bytes(2, "big")
              + tracks.to_bytes(2, "big") + ppqn.to_bytes(2, "big"))
    chunks = b""
    for _ in range(tracks):
        body = bytearray()
        for _ in range(rng.randrange(20, 120)):
            body += encode_vlq(rng.choice((0, 0, 1, 7, 99)))
            body += _random_message(rng)
        body += encode_vlq(0) + b"\xFF\x2F\x00"
        chunks += b"MTrk" + len(body).to_bytes(4, "big") + bytes(body)
    return header + chunks


class FuzzTest(unittest.TestCase):
    def test_random_files_survive_random_feeds(self) -> None:
        rng = random.Random(7)
        for trial in range(60):
            tracks = rng.randrange(1, 4)
            midi = _random_midi(rng, tracks)
            ref_division, ref_tracks = parse_file(midi)
            ref_events = [event for track in ref_tracks for event in track]

            pattern = tuple(rng.randint(1, 128)
                            for _ in range(rng.randint(1, 5)))
            parser = StreamParser()
            streamed: list = []
            pos = 0
            i = 0
            while pos < len(midi):
                size = pattern[i % len(pattern)]
                streamed.extend(parser.feed(midi[pos:pos + size]))
                pos += size
                i += 1
            division, got_tracks = parser.finish()
            self.assertEqual(division, ref_division)
            self.assertEqual(
                [event for track in got_tracks for event in track],
                ref_events)
            self.assertEqual(streamed, ref_events)

    def test_truncation_never_emits_spurious_events(self) -> None:
        rng = random.Random(11)
        midi = _random_midi(rng, 2)
        for cut in range(1, len(midi)):
            parser = StreamParser()
            try:
                parser.feed(midi[:cut])
                parser.finish()
            except ValueError:
                continue
            # If it parses, it must be the exact prefix the reference
            # reader would also accept (only the full file ends cleanly).
            if cut != len(midi):
                self.fail(f"truncated input at {cut} parsed as complete")

    def test_garbage_input_raises_value_error(self) -> None:
        rng = random.Random(13)
        for _ in range(20):
            garbage = bytes(rng.randrange(256) for _ in range(200))
            parser = StreamParser()
            with self.assertRaises(ValueError):
                parser.feed(garbage)
                parser.finish()


if __name__ == "__main__":
    unittest.main()
