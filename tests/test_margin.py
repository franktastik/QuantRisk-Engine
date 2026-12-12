import math
import unittest

from quantrisk.margin import IsolatedPosition, evaluate_position, liquidation_price


class MarginTests(unittest.TestCase):
    def position(self, **overrides):
        values = {"symbol": "BTC", "quantity": 2.0, "entry_price": 100.0, "collateral": 50.0, "maintenance_rate": 0.10}
        return IsolatedPosition(**(values | overrides))

    def test_long_mark_pnl_and_equity(self):
        snapshot = evaluate_position(self.position(funding_paid=3, fees_paid=2), 90)
        self.assertEqual(snapshot.signed_exposure, 180)
        self.assertEqual(snapshot.unrealized_pnl, -20)
        self.assertEqual(snapshot.equity, 25)
        self.assertEqual(snapshot.maintenance_required, 18)
        self.assertAlmostEqual(snapshot.leverage, 7.2)
        self.assertFalse(snapshot.margin_breached)

    def test_short_pnl_sign(self):
        snapshot = evaluate_position(self.position(quantity=-2), 90)
        self.assertEqual(snapshot.unrealized_pnl, 20)
        self.assertEqual(snapshot.signed_exposure, -180)
        self.assertEqual(snapshot.equity, 70)

    def test_long_boundary_solves_equity_equal_maintenance(self):
        position = self.position()
        price = liquidation_price(position)
        self.assertAlmostEqual(price, 150 / 1.8)
        self.assertAlmostEqual(50 + 2 * (price - 100), 0.1 * 2 * price)
        self.assertTrue(evaluate_position(position, price).margin_breached)
        self.assertTrue(evaluate_position(position, price - 0.01).margin_breached)
        self.assertFalse(evaluate_position(position, price + 0.01).margin_breached)

    def test_short_boundary_solves_equity_equal_maintenance(self):
        position = self.position(quantity=-2)
        price = liquidation_price(position)
        self.assertAlmostEqual(price, 250 / 2.2)
        self.assertAlmostEqual(50 - 2 * (price - 100), 0.1 * 2 * price)
        self.assertTrue(evaluate_position(position, price).margin_breached)
        self.assertFalse(evaluate_position(position, price - 0.01).margin_breached)
        self.assertTrue(evaluate_position(position, price + 0.01).margin_breached)

    def test_funding_and_fees_are_booked_into_boundary(self):
        price = liquidation_price(self.position(funding_paid=5, fees_paid=5))
        self.assertAlmostEqual(price, 160 / 1.8)
        received = liquidation_price(self.position(funding_paid=-5))
        self.assertLess(received, liquidation_price(self.position()))

    def test_fully_collateralized_long_has_no_positive_boundary(self):
        snapshot = evaluate_position(self.position(collateral=200), 0.01)
        self.assertIsNone(snapshot.liquidation_price)
        self.assertEqual(snapshot.liquidation_regime, "no_positive_boundary")
        self.assertFalse(snapshot.margin_breached)

    def test_bankrupt_short_without_positive_boundary_still_breaches(self):
        snapshot = evaluate_position(self.position(quantity=-2, funding_paid=300), 10)
        self.assertIsNone(snapshot.liquidation_price)
        self.assertEqual(snapshot.liquidation_regime, "breached_at_all_positive_marks")
        self.assertTrue(snapshot.margin_breached)
        self.assertIsNone(snapshot.leverage)
        self.assertIsNone(snapshot.margin_utilization)

    def test_exact_simple_boundary_breaches(self):
        # m=0 yields an exactly representable boundary, avoiding rounding ambiguity.
        snapshot = evaluate_position(self.position(maintenance_rate=0), 75)
        self.assertEqual(snapshot.equity, 0)
        self.assertTrue(snapshot.margin_breached)

    def test_bad_positions_and_marks(self):
        for overrides in [{"quantity": 0}, {"entry_price": 0}, {"collateral": -1}, {"maintenance_rate": 1}, {"maintenance_rate": -0.1}, {"fees_paid": -1}, {"quantity": math.nan}, {"symbol": ""}]:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.position(**overrides)
        for mark in [0, -1, math.inf, math.nan]:
            with self.subTest(mark=mark), self.assertRaises(ValueError):
                evaluate_position(self.position(), mark)


if __name__ == "__main__":
    unittest.main()
