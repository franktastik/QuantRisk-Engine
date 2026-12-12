import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quantrisk.controls import RiskLimits, evaluate_limits


class ControlTests(unittest.TestCase):
    def evaluate(self, **overrides):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        values = {"equity": 100, "gross_exposure": 400, "maintenance_required": 10,
                  "mark_timestamp": now - timedelta(seconds=10), "now": now,
                  "limits": RiskLimits(max_leverage=5, max_mark_age_seconds=30)}
        return {result.code for result in evaluate_limits(**(values | overrides))}

    def test_healthy_position(self):
        self.assertEqual(self.evaluate(), set())

    def test_stale_and_future_marks(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(self.evaluate(mark_timestamp=now - timedelta(seconds=31)), {"STALE_MARK"})
        self.assertEqual(self.evaluate(mark_timestamp=now + timedelta(seconds=1)), {"FUTURE_MARK"})
        self.assertEqual(self.evaluate(mark_timestamp=now - timedelta(seconds=30)), set())

    def test_dst_fold_uses_elapsed_time_for_stale_and_future_marks(self):
        try:
            tallinn = ZoneInfo("Europe/Tallinn")
        except ZoneInfoNotFoundError:
            self.skipTest("System IANA timezone database is not installed")
        # Tallinn's repeated 03:00 hour: these instants are 3,610 seconds apart.
        mark = datetime(2026, 10, 25, 3, 0, 0, tzinfo=tallinn, fold=0)
        now = datetime(2026, 10, 25, 3, 0, 10, tzinfo=tallinn, fold=1)
        self.assertEqual((now.astimezone(timezone.utc) - mark.astimezone(timezone.utc)).total_seconds(), 3610)
        self.assertEqual(self.evaluate(mark_timestamp=mark, now=now), {"STALE_MARK"})
        self.assertEqual(self.evaluate(mark_timestamp=now, now=mark), {"FUTURE_MARK"})

    def test_nonpositive_equity_and_maintenance(self):
        self.assertEqual(self.evaluate(equity=0), {"NONPOSITIVE_EQUITY", "MAINTENANCE_BREACH"})
        self.assertEqual(self.evaluate(equity=10, gross_exposure=0), {"MAINTENANCE_BREACH"})

    def test_leverage_boundary(self):
        self.assertEqual(self.evaluate(gross_exposure=500), set())
        self.assertEqual(self.evaluate(gross_exposure=501), {"LEVERAGE_LIMIT"})

    def test_requires_aware_time_and_finite_nonnegative_exposure(self):
        for override in [{"now": datetime(2026, 1, 1)}, {"gross_exposure": -1}, {"maintenance_required": -1}, {"equity": float("nan")}]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.evaluate(**override)


if __name__ == "__main__":
    unittest.main()
