"""Fast smoke test for the two-process, 16-stream benchmark path."""

from __future__ import annotations

import unittest

from pedal_viewer.benchmark import run_benchmark
from pedal_viewer.material import build_long_session


class BenchmarkSmokeTest(unittest.TestCase):
    def test_small_run_matches_reference_within_one_sample(self) -> None:
        midi, _info = build_long_session(cycles=40)
        report = run_benchmark(
            midi, streams=4, target_eps=2000, workers=2,
            duration_cap=30.0)
        self.assertTrue(
            all(result["ok"] for result in report["results"]),
            msg=str(report["results"]))
        self.assertLessEqual(report["max_stop_frame_delta"], 1)
        self.assertTrue(report["all_matched_reference"])
        self.assertEqual(len(report["results"]), 4)


if __name__ == "__main__":
    unittest.main()
