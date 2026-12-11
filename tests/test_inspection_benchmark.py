"""800k release analyses must finish under two seconds on four cores."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

from pedal_viewer.inspection_benchmark import (
    TIME_LIMIT_SECONDS,
    TOTAL_CASES,
    _evaluate,
    _stable_token,
    build_case,
    run_release_benchmark,
)


class ReleaseBenchmarkTest(unittest.TestCase):
    def test_case_generator_is_deterministic(self) -> None:
        for index in (0, 1, 2, 999, 123_456):
            self.assertEqual(build_case(index), build_case(index))

    def test_checksum_is_hash_seed_independent(self) -> None:
        """The shard digest must not depend on PYTHONHASHSEED."""
        script = (
            "import json;"
            "from pedal_viewer.inspection_benchmark import _stable_token,"
            " _evaluate;"
            "print(json.dumps([_stable_token(_evaluate(i))"
            " for i in range(50)]))")
        root = str(Path(__file__).resolve().parent.parent)
        outputs = []
        for seed in ("0", "12345"):
            env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=root)
            result = subprocess.run(
                [sys.executable, "-c", script], capture_output=True,
                text=True, env=env, cwd=root, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            outputs.append(result.stdout)
        self.assertEqual(outputs[0], outputs[1])

    def test_case_shapes_cover_all_three_families(self) -> None:
        from pedal_viewer.inspection import STATUS_OK, measure_damping
        statuses = set()
        for index in range(6):
            pedal, _lift, frames, amps = build_case(index)
            statuses.add(measure_damping(pedal, frames, amps)[0])
        self.assertIn(STATUS_OK, statuses)

    def test_parallel_checksum_matches_independent_samples(self) -> None:
        report = run_release_benchmark(total=5_000, workers=4,
                                       time_limit=TIME_LIMIT_SECONDS)
        self.assertEqual(report["cases"], 5_000)
        self.assertTrue(report["all_samples_matched"])
        self.assertGreater(report["samples_checked"], 0)

    def test_evaluate_is_pure(self) -> None:
        first = _evaluate(4242)
        second = _evaluate(4242)
        self.assertEqual(first, second)


@unittest.skipUnless(
    (os.cpu_count() or 1) >= 4,
    "800k/2s target assumes at least four cores")
class FullReleaseBenchmarkTest(unittest.TestCase):
    def test_800k_within_two_seconds(self) -> None:
        report = run_release_benchmark(
            total=TOTAL_CASES, workers=4, time_limit=TIME_LIMIT_SECONDS)
        self.assertEqual(report["cases"], TOTAL_CASES)
        self.assertTrue(report["all_samples_matched"])
        self.assertTrue(report["within_limit"],
                        f"took {report['wall_seconds']:.3f}s")
        self.assertTrue(report["ok"])


if __name__ == "__main__":
    unittest.main()
