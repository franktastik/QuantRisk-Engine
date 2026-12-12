import json
import subprocess
import sys
import unittest
from pathlib import Path

from benchmarks.run import Workload, measure


ROOT = Path(__file__).resolve().parents[1]


class BenchmarksTests(unittest.TestCase):
    def test_summary_excludes_warmup_and_counts_validation_failures(self):
        readings = iter([ValueError("warm-up"), 10, 20, ValueError("measured"), 40])

        def sample():
            reading = next(readings)
            if isinstance(reading, Exception):
                raise reading
            return reading

        result, = measure([Workload("example", "validated work", "rows", 2, sample)],
                          rounds=1, warmup=1, samples=4)
        self.assertEqual((result["successful_samples"], result["failed_samples"], result["warmup_failures"]), (3, 1, 1))
        self.assertEqual(result["rounds"][0]["samples_ns"], [10, 20, 40])
        self.assertEqual(result["latency_ns"], {"p50": 20, "p95": 40, "p99": 40})
        self.assertEqual(result["work_units_per_second"], 6_000_000_000 / 70)

    def test_cli_measures_each_offline_path(self):
        output = subprocess.check_output([
            sys.executable, "benchmarks/run.py", "--records", "12", "--losses", "101",
            "--rounds", "2", "--warmup", "1", "--samples", "3",
        ], cwd=ROOT)
        report = json.loads(output)
        self.assertEqual(report["failures"], 0)
        self.assertEqual(report["workload"]["recording_records"], 12)
        self.assertEqual([row["name"] for row in report["results"]], [
            "SQLite ingestion", "Per-mark valuation", "Full SQLite replay", "Historical VaR/ES", "Normal VaR/ES",
        ])
        for result in report["results"]:
            self.assertEqual(result["successful_samples"], 6)
            self.assertGreater(result["latency_ns"]["p50"], 0)
            self.assertEqual(len(result["rounds"]), 2)
