"""Throughput benchmark: 800k release analyses across four cores.

The workload is generated procedurally from the case index, so neither the
parent nor the workers need to ship sample arrays around.  Each worker owns a
contiguous index range, runs the same :func:`measure_damping` used by the
inspection path, and returns a checksum plus a few sample rows.  The parent
recomputes those samples independently to prove the parallel result is real.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import time
from concurrent.futures import ProcessPoolExecutor

from .inspection import measure_damping

TOTAL_CASES = 800_000
WORKERS = 4
TIME_LIMIT_SECONDS = 2.0
_SAMPLE_STRIDE = 15_737


def _lcg(state: int) -> tuple[int, int]:
    state = (state * 1_103_515_245 + 12_345) & 0x7FFFFFFF
    return state, state


def build_case(index: int) -> tuple[int, int, list[int], list[int]]:
    """Return ``(pedal_frame, lift_frame, frames, amps)`` for one case.

    Three shapes are interleaved deterministically: clean damping, genuine
    hysteresis, and a truncated pickup (no post-release samples at all).
    """
    state = index & 0x7FFFFFFF
    state, r = _lcg(state)
    kind = r % 3
    pedal_frame = 20_000 + (index % 997) * 3 + (r % 7)
    lift_frame = pedal_frame - (r % 1_800 + 1)
    step = 240
    frames: list[int] = []
    amps: list[int] = []
    if kind == 2:                       # truncated: nothing after the tail
        for offset in range(-6_000, 0, step):
            frames.append(pedal_frame + offset)
            amps.append(9_000 if (state >> 4) % 2 else 4_000)
        return pedal_frame, lift_frame, frames, amps
    # Sustained part: loud.  Post-tail: silent (clean) or loud (hysteresis).
    for offset in range(-6_000, 0, step):
        frames.append(pedal_frame + offset)
        amps.append(9_000 if (state >> 3) % 5 else 3_000)
    if kind == 0:                       # clean
        post = range(0, 1_200, step)
        for offset in post:
            frames.append(pedal_frame + offset)
            amps.append(400)
    else:                               # hysteresis
        post = range(0, 9_600, step)
        for offset in post:
            frames.append(pedal_frame + offset)
            amps.append(7_500 if (state >> 2) % 4 else 2_500)
    return pedal_frame, lift_frame, frames, amps


def _evaluate(index: int) -> tuple:
    pedal_frame, _lift_frame, frames, amps = build_case(index)
    status, last_ring, peak, paired = measure_damping(
        pedal_frame, frames, amps)
    return (index, status, last_ring, peak, paired)


def _shard(args: tuple[int, int, int | None]) -> dict:
    start, stop, core = args
    if core is not None:
        try:
            os.sched_setaffinity(0, {core})
        except (AttributeError, OSError):
            pass
    checksum = 0
    samples = []
    for index in range(start, stop):
        result = _evaluate(index)
        checksum = (checksum * 1_000_003 + _stable_token(result)) \
            & 0xFFFFFFFFFFFF
        if index % _SAMPLE_STRIDE == 0:
            samples.append(result)
    return {"count": stop - start, "checksum": checksum, "samples": samples,
            "pid": os.getpid()}


_STATUS_TOKEN = {"ok": 1, "hysteresis": 2, "pickup_truncated": 3,
                 "no_pickup": 4}


def _stable_token(result: tuple) -> int:
    """Deterministic digest of one result, independent of PYTHONHASHSEED."""
    _index, status, last_ring, peak, paired = result
    token = _STATUS_TOKEN.get(status, 0)
    token = token * 1_000_003 + (last_ring if last_ring is not None else 0)
    token = token * 1_000_003 + peak
    token = token * 1_000_003 + (1 if paired else 0)
    return token & 0xFFFFFFFFFFFF


def _available_cores() -> list[int]:
    try:
        cores = sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cores = list(range(os.cpu_count() or 1))
    return cores


def run_release_benchmark(total: int = TOTAL_CASES, workers: int = WORKERS,
                          time_limit: float = TIME_LIMIT_SECONDS) -> dict:
    cores = _available_cores()
    workers = max(1, min(workers, len(cores)))
    bounds = []
    per = total // workers
    remainder = total - per * workers
    start = 0
    for worker in range(workers):
        stop = start + per + (1 if worker < remainder else 0)
        bounds.append((start, stop, cores[worker % len(cores)]))
        start = stop

    wall_start = time.perf_counter()
    ctx = mp.get_context("spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
        shards = list(pool.map(_shard, bounds))
    wall = time.perf_counter() - wall_start

    combined = 0
    total_done = 0
    matched_samples = 0
    sample_total = 0
    for shard in shards:
        combined = (combined * 1_000_003 + shard["checksum"]) & 0xFFFFFFFFFFFF
        total_done += shard["count"]
        for result in shard["samples"]:
            sample_total += 1
            if _evaluate(result[0]) == result:
                matched_samples += 1

    rate = total_done / wall if wall else 0.0
    return {
        "cases": total_done,
        "workers": workers,
        "pinned_cores": cores[:workers],
        "wall_seconds": wall,
        "rate_per_second": rate,
        "checksum": combined,
        "samples_checked": sample_total,
        "samples_matched": matched_samples,
        "all_samples_matched": matched_samples == sample_total,
        "time_limit_seconds": time_limit,
        "within_limit": wall <= time_limit,
        "ok": (total_done == total and matched_samples == sample_total
               and wall <= time_limit),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="800k release benchmark")
    parser.add_argument("--total", type=int, default=TOTAL_CASES)
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--time-limit", type=float, default=TIME_LIMIT_SECONDS)
    args = parser.parse_args(argv)
    report = run_release_benchmark(args.total, args.workers, args.time_limit)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
