import math
import unittest

from quantrisk.portfolio import ewma_forecast_variance, portfolio_losses


class PortfolioTests(unittest.TestCase):
    def test_long_short_and_fixed_exposure(self):
        losses = portfolio_losses([[0.10, -0.10], [-0.20, 0.20]], [1000, -500])
        self.assertEqual(losses, (-150.0, 300.0))

    def test_price_can_fall_to_zero_and_zero_exposure(self):
        self.assertEqual(portfolio_losses([[-1, -1]], [100, 0]), (100,))

    def test_dimension_and_input_validation(self):
        cases = [([], [1]), ([[0.1]], []), ([[0.1, 0.2]], [1]), ([[math.nan]], [1]), ([[0.1]], [math.inf]), ([[-1.01]], [1])]
        for rows, exposures in cases:
            with self.subTest(rows=rows, exposures=exposures), self.assertRaises(ValueError):
                portfolio_losses(rows, exposures)

    def test_large_finite_operands_cannot_silently_overflow(self):
        with self.assertRaises(ValueError):
            portfolio_losses([[10]], [1e308])

    def test_ewma_exact_recursion(self):
        # v0=.01, then .5*.01+.5*.1²=.01, then .5*.01+.5*.2²=.025.
        self.assertAlmostEqual(ewma_forecast_variance([0.1, -0.2], initial_variance=0.01, decay=0.5), 0.025)

    def test_ewma_explicit_initialization_and_empty_history(self):
        self.assertEqual(ewma_forecast_variance([], initial_variance=0.2), 0.2)
        self.assertAlmostEqual(ewma_forecast_variance([0.1], initial_variance=0.2, decay=0), 0.01)

    def test_ewma_bad_parameters(self):
        for initial, decay in [(-1, 0.94), (math.nan, 0.94), (1, 1), (1, -0.1), (1, math.inf)]:
            with self.subTest(initial=initial, decay=decay), self.assertRaises(ValueError):
                ewma_forecast_variance([0.1], initial_variance=initial, decay=decay)
        with self.assertRaises(ValueError):
            ewma_forecast_variance([math.inf], initial_variance=0)


if __name__ == "__main__":
    unittest.main()
