"""Concurrency benchmark for the streaming pipeline.

Two worker processes (one per core) each host half of the 16 replay
streams. Every stream paces its feed at 2000 events/second and then
checks its analysis against the whole-file reference, including the
exact stop order and the one-sample-period timing bound.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

from .engine import analyze_events
from .midi import StreamParser
from .pipeline import analyze_reference, iter_feed

STREAMS = 16
EVENTS_PER_SECOND = 2000
WORKERS = 2


@dataclass(slots=True)
class StreamResult:
    stream_id: int
    pid: int
    events: int
    paced_seconds: float
    rate_eps: float
    raw_seconds: float
    raw_rate_eps: float
    matched_reference: bool
    max_stop_frame_delta: int
    ok: bool
    error: str = ""


def _stream_worker(stream_id: int, midi: bytes, chunk_sizes: tuple[int, ...],
                   target_eps: int, duration_cap: float) -> StreamResult:
    pid = os.getpid()
    try:
        reference = analyze_reference(midi)
        ref_order = reference.stop_order
        ref_frames = {n.note_id: reference.frame_at(n.stop_tick)
                      for n in reference.notes}
        ref_signature = [(n.note_id, n.lift_tick, n.stop_tick, n.stop_reason)
                         for n in reference.notes]

        # Paced replay: feed bytes in chunks, throttle to target_eps events.
        parser = StreamParser()
        collected: list = []
        start = time.perf_counter()
        deadline = start + duration_cap
        produced = 0
        last_second_mark = 0
        pos = 0
        size_index = 0
        total = len(midi)
        while pos < total:
            size = chunk_sizes[size_index % len(chunk_sizes)]
            size_index += 1
            batch = parser.feed(midi[pos:pos + size])
            collected.extend(batch)
            produced += len(batch)
            pos += size
            seconds_full = produced // target_eps
            if seconds_full > last_second_mark:
                last_second_mark = seconds_full
                delay = start + seconds_full - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                if time.perf_counter() >= deadline:
                    break
        division, _tracks = parser.finish()
        paced_elapsed = time.perf_counter() - start
        paced = analyze_events(division, collected)

        # Raw, unthrottled throughput on the same stream.
        raw_start = time.perf_counter()
        raw_parser = StreamParser()
        raw_events = list(iter_feed(raw_parser, midi, chunk_sizes))
        raw_division, _ = raw_parser.finish()
        raw_elapsed = time.perf_counter() - raw_start
        raw_analysis = analyze_events(raw_division, raw_events)

        max_delta = max(
            abs(raw_analysis.frame_at(n.stop_tick)
                - ref_frames[n.note_id])
            for n in raw_analysis.notes)
        paced_signature = [(n.note_id, n.lift_tick, n.stop_tick,
                            n.stop_reason) for n in paced.notes]
        matched = (
            paced.stop_order == ref_order
            and raw_analysis.stop_order == ref_order
            and paced_signature == ref_signature
        )
        return StreamResult(
            stream_id=stream_id, pid=pid, events=produced,
            paced_seconds=paced_elapsed,
            rate_eps=produced / paced_elapsed,
            raw_seconds=raw_elapsed,
            raw_rate_eps=len(raw_events) / raw_elapsed,
            matched_reference=matched,
            max_stop_frame_delta=max_delta,
            ok=matched and max_delta <= 1)
    except Exception as exc:  # reported back instead of killing the pool
        return StreamResult(
            stream_id=stream_id, pid=pid, events=0,
            paced_seconds=0.0, rate_eps=0.0,
            raw_seconds=0.0, raw_rate_eps=0.0,
            matched_reference=False, max_stop_frame_delta=-1,
            ok=False, error=repr(exc))


def _worker_batch(args) -> list[StreamResult]:
    stream_ids, midi, chunk_sizes, target_eps, duration_cap, core = args
    _init_worker(core)
    with ThreadPoolExecutor(max_workers=len(stream_ids)) as pool:
        futures = [
            pool.submit(_stream_worker, sid, midi, chunk_sizes,
                        target_eps, duration_cap)
            for sid in stream_ids]
        return [future.result() for future in futures]


def _pin_two_cores() -> tuple[int, int] | None:
    try:
        affinity = sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return None
    if len(affinity) < 2:
        return None
    return affinity[0], affinity[1]


def _init_worker(core: int | None) -> None:
    if core is None:
        return
    try:
        os.sched_setaffinity(0, {core})
    except (AttributeError, OSError):
        pass


def run_benchmark(midi: bytes, streams: int = STREAMS,
                  target_eps: int = EVENTS_PER_SECOND,
                  workers: int = WORKERS,
                  chunk_sizes: tuple[int, ...] = (1, 1, 3, 7, 64, 255),
                  duration_cap: float = 30.0) -> dict:
    cores = _pin_two_cores()
    ctx = mp.get_context("spawn")
    assignments = [list(range(i, streams, workers)) for i in range(workers)]
    worker_cores = (list(cores) + [None] * workers)[:workers] if cores \
        else [None] * workers
    payload = [(ids, midi, chunk_sizes, target_eps, duration_cap,
                worker_cores[index])
               for index, ids in enumerate(assignments)]

    wall_start = time.perf_counter()
    with ctx.Pool(processes=workers) as pool:
        batches = pool.map(_worker_batch, payload)
    wall = time.perf_counter() - wall_start
    results = [result for batch in batches for result in batch]
    results.sort(key=lambda r: r.stream_id)

    total_events = sum(r.events for r in results)
    aggregate_rate = total_events / wall
    mean_paced = (sum(r.paced_seconds for r in results) / len(results)
                  if results else 1e-9)
    return {
        "streams": streams,
        "workers": workers,
        "target_eps_per_stream": target_eps,
        "required_aggregate_eps": streams * target_eps,
        "pinned_cores": list(cores) if cores else None,
        "wall_seconds": wall,
        "aggregate_eps": aggregate_rate,
        "concurrent_aggregate_eps": total_events / max(mean_paced, 1e-9),
        "min_stream_eps": min(r.rate_eps for r in results),
        "max_raw_eps": max(r.raw_rate_eps for r in results),
        "min_raw_eps": min(r.raw_rate_eps for r in results),
        "max_stop_frame_delta": max(r.max_stop_frame_delta for r in results),
        "all_matched_reference": all(r.matched_reference for r in results),
        "all_ok": (
            all(r.ok for r in results)
            and total_events / max(mean_paced, 1e-9)
            >= streams * target_eps
            and min(r.rate_eps for r in results) >= target_eps * 0.95
        ),
        "results": [asdict(r) for r in results],
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    from .material import build_long_session

    parser = argparse.ArgumentParser(description="16-way replay benchmark")
    parser.add_argument("--streams", type=int, default=STREAMS)
    parser.add_argument("--target-eps", type=int, default=EVENTS_PER_SECOND)
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--duration-cap", type=float, default=30.0)
    parser.add_argument("--cycles", type=int, default=1400,
                        help="pedal cycles in the long session material")
    args = parser.parse_args(argv)

    midi, info = build_long_session(cycles=args.cycles)
    report = run_benchmark(
        midi, streams=args.streams, target_eps=args.target_eps,
        workers=args.workers, duration_cap=args.duration_cap)
    report["material"] = info
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
