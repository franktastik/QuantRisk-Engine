import json
import subprocess
import sys
import unittest

from quantrisk.cli import demo_report


class DemoTests(unittest.TestCase):
    def test_deterministic_report_is_explicitly_synthetic(self):
        first = demo_report()
        self.assertEqual(first, demo_report())
        self.assertEqual(first["data_kind"], "synthetic")
        self.assertEqual(first["scenario_portfolio"]["historical"]["observations"], 512)
        self.assertEqual(first["isolated_position_limit_breaches"][0]["code"], "LEVERAGE_LIMIT")
        json.dumps(first, allow_nan=False)

    def test_module_cli_json(self):
        completed = subprocess.run([sys.executable, "-m", "quantrisk", "demo"], check=True, text=True, capture_output=True)
        report = json.loads(completed.stdout)
        self.assertEqual(report, demo_report())


if __name__ == "__main__":
    unittest.main()
