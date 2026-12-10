"""Glue between byte streams (files, sockets, tests) and the engine."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .engine import DEFAULT_SAMPLE_RATE, Analysis, SustainEngine
from .midi import MidiEvent, StreamParser, parse_file


def iter_feed(parser: StreamParser, data: bytes,
              chunk_sizes: Iterable[int]) -> Iterator[MidiEvent]:
    """Yield events while feeding ``data`` in the given chunk sizes.

    The chunk list cycles, so callers can model both trickle feeds
    (``[1]``) and bursty feeds (e.g. ``[1, 1, 64, 3, 4096]``).
    """
    sizes = list(chunk_sizes)
    if not sizes:
        raise ValueError("chunk_sizes must not be empty")
    pos = 0
    i = 0
    total = len(data)
    while pos < total:
        size = sizes[i % len(sizes)]
        i += 1
        if size <= 0:
            raise ValueError("chunk sizes must be positive")
        yield from parser.feed(data[pos:pos + size])
        pos += size


def analyze_stream(data: bytes, chunk_sizes: Iterable[int] = (1,),
                   sample_rate: int = DEFAULT_SAMPLE_RATE) -> Analysis:
    parser = StreamParser()
    events: list[MidiEvent] = []
    for event in iter_feed(parser, data, chunk_sizes):
        events.append(event)
    division, _tracks = parser.finish()
    engine = SustainEngine(division, sample_rate)
    for event in events:
        engine.feed(event)
    return engine.finish()


def analyze_reference(data: bytes,
                      sample_rate: int = DEFAULT_SAMPLE_RATE) -> Analysis:
    division, tracks = parse_file(data)
    engine = SustainEngine(division, sample_rate)
    for track in tracks:
        for event in track:
            engine.feed(event)
    return engine.finish()
