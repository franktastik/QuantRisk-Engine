import math
import random
import unittest

from quantrisk.risk import historical_risk, normal_risk, normal_risk_from_moments


class HistoricalRiskTests(unittest.TestCase):
    def test_inverse_cdf_differs_from_interpolated_quantile(self):
        result = historical_risk([0, 1, 2, 10], 0.75)
        self.assertEqual(result.var, 2)
        self.assertEqual(result.expected_shortfall, 10)
        self.assertEqual(result.observations, 4)

    def test_fractional_tail_observation(self):
        # Worst 1.5 observations: all of 10 plus half of 2.
        result = historical_risk([0, 1, 2, 10], 0.625)
        self.assertEqual(result.var, 2)
        self.assertAlmostEqual(result.expected_shortfall, 22 / 3)

    def test_tied_quantile_does_not_inflate_tail_mass(self):
        result = historical_risk([0, 2, 2, 10], 0.5)
        self.assertEqual(result.var, 2)
        self.assertEqual(result.expected_shortfall, 6)

    def test_decimal_rank_boundary(self):
        self.assertEqual(historical_risk(range(1, 101), 0.07).var, 7)

    def test_one_observation_and_tiny_tail(self):
        result = historical_risk([-5], 0.9999999999999999)
        self.assertEqual(result.var, -5)
        self.assertEqual(result.expected_shortfall, -5)

    def test_all_gains_not_floored_at_zero(self):
        result = historical_risk([-8, -4, -2, -1], 0.75)
        self.assertEqual(result.var, -2)
        self.assertEqual(result.expected_shortfall, -1)

    def test_generator_inputs(self):
        result = historical_risk((x for x in [1, 2, 3, 4]), 0.5)
        self.assertEqual(result.var, 2)
        self.assertEqual(result.expected_shortfall, 3.5)

    def test_translation_scaling_and_tail_order(self):
        data = [random.Random(seed).uniform(-5, 10) for seed in range(80)]
        original = historical_risk(data, 0.93)
        transformed = historical_risk([3 * x + 7 for x in data], 0.93)
        self.assertAlmostEqual(transformed.var, 3 * original.var + 7)
        self.assertAlmostEqual(transformed.expected_shortfall, 3 * original.expected_shortfall + 7)
        self.assertGreaterEqual(original.expected_shortfall, original.var)
        lower = historical_risk(data, 0.85)
        self.assertLessEqual(lower.var, original.var)
        self.assertLessEqual(lower.expected_shortfall, original.expected_shortfall)

    def test_rejects_bad_confidence_and_data(self):
        for level in [0, 1, -0.5, 2, math.nan, math.inf, True, "0.99"]:
            with self.subTest(level=level), self.assertRaises(ValueError):
                historical_risk([1, 2], level)
        for values in [[], [math.nan], [math.inf], [-math.inf], [True], ["1"], None]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                historical_risk(values)


class NormalRiskTests(unittest.TestCase):
    def test_standard_normal_reference_at_975_percent(self):
        result = normal_risk_from_moments(0, 1, 0.975)
        self.assertAlmostEqual(result.var, 1.959963984540054, places=12)
        self.assertAlmostEqual(result.expected_shortfall, 2.3378027922014133, places=12)

    def test_fitted_standard_deviation_uses_ddof_one(self):
        # Mean 0, sample variance 1 (population variance would be 2/3).
        result = normal_risk([-1, 0, 1], 0.975)
        self.assertAlmostEqual(result.var, 1.959963984540054, places=12)
        self.assertEqual(result.observations, 3)

    def test_zero_volatility_and_negative_mean(self):
        for result in [normal_risk([-7, -7, -7]), normal_risk_from_moments(-7, 0)]:
            self.assertEqual(result.var, -7)
            self.assertEqual(result.expected_shortfall, -7)

    def test_affine_transformation(self):
        result = normal_risk_from_moments(10, 2, 0.975, observations=100)
        self.assertAlmostEqual(result.var, 10 + 2 * 1.959963984540054)
        self.assertAlmostEqual(result.expected_shortfall, 10 + 2 * 2.3378027922014133)
        self.assertEqual(result.observations, 100)

    def test_rejects_insufficient_nonfinite_and_invalid_moments(self):
        for values in [[], [1], [1, math.nan], [1, math.inf]]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                normal_risk(values)
        for mean, volatility in [(math.nan, 1), (0, math.inf), (0, -1)]:
            with self.subTest(mean=mean, volatility=volatility), self.assertRaises(ValueError):
                normal_risk_from_moments(mean, volatility)
        for count in [-1, 1.2, True]:
            with self.subTest(count=count), self.assertRaises(ValueError):
                normal_risk_from_moments(0, 1, observations=count)


if __name__ == "__main__":
    unittest.main()
