import io
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from quantrisk.margin_metadata import INFO_ENDPOINT, fetch_margin_metadata, load_margin_snapshot, write_new_snapshot
from quantrisk.stress import stress_report
from quantrisk.tiered_margin import MarginTable, TieredPosition, evaluate_tiered_position


ROOT = Path(__file__).resolve().parents[1]
META = ROOT / "examples" / "hyperliquid-mainnet-meta-2026-12-12.json"
SCENARIOS = ROOT / "examples" / "synthetic-isolated-stress.json"
REFERENCE = ROOT / "tests" / "fixtures" / "hyperliquid-margin-reference.json"


class TieredMarginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(META.read_text(encoding="utf-8"))
        cls.snapshot = load_margin_snapshot(cls.document)
        cls.reference = json.loads(REFERENCE.read_text(encoding="utf-8"))

    def test_published_mainnet_brackets_against_live_metadata(self):
        for case in self.reference["tier_cases"]:
            with self.subTest(case=case):
                symbol = case["symbol"]
                table = self.snapshot.markets[symbol].table
                position = TieredPosition(symbol, 1, case["notional"], "10000000")
                risk = evaluate_tiered_position(position, case["notional"], table)
                self.assertEqual(risk.tier.max_leverage, case["max_leverage"])
                self.assertEqual(risk.maintenance_required, Fraction(case["maintenance"]))
        upper = self.snapshot.markets["BTC"].table.tiers[1]
        self.assertEqual(upper.maintenance_deduction, 1_875_000)

    def test_published_isolated_account_example(self):
        case = self.reference["isolated_example"]
        quantity, entry, raw_usd = (Fraction(case[key]) for key in ("szi", "entryPx", "rawUsd"))
        position = TieredPosition(case["coin"], quantity, entry, raw_usd + quantity * entry)
        table = MarginTable([(0, case["maxLeverage"])])
        risk = evaluate_tiered_position(position, Fraction(case["positionValue"]) / quantity, table)
        self.assertEqual(risk.equity, Fraction(case["marginUsed"]))
        self.assertEqual(risk.unrealized_pnl, Fraction(case["unrealizedPnl"]))
        # Half a unit in the last published cash digit propagates through the price slope.
        slope = quantity * (1 - table.tiers[0].maintenance_rate)
        tolerance = Fraction("0.0000005") / slope + Fraction("0.000000005")
        self.assertLessEqual(abs(risk.liquidation_boundary_price - Fraction(case["liquidationPx"])), tolerance)

    def test_deduction_accumulates_across_three_tiers(self):
        table = MarginTable([(0, 40), (100, 25), (500, 10)])
        risk = evaluate_tiered_position(TieredPosition("BTC", 1, 600, 100), 600, table)
        self.assertEqual(risk.tier.maintenance_deduction, Fraction("15.75"))
        self.assertEqual(risk.maintenance_required, Fraction("14.25"))

    def test_long_and_short_boundary_in_different_tier_from_mark(self):
        table = self.snapshot.markets["BTC"].table
        for position, expected_boundary in (
            (TieredPosition("BTC", 3000, 56000, 5_000_000), Fraction(161_125_000, 2925)),
            (TieredPosition("BTC", -3000, 49000, 6_000_000), Fraction(154_875_000, 3075)),
        ):
            with self.subTest(position=position):
                risk = evaluate_tiered_position(position, 49_999, table)
                self.assertEqual(risk.tier.max_leverage, 40)
                self.assertEqual(risk.liquidation_boundary_tier.max_leverage, 20)
                self.assertEqual(risk.liquidation_boundary_price, expected_boundary)
                equal = evaluate_tiered_position(position, expected_boundary, table)
                self.assertEqual(equal.margin_status, "at_maintenance")
                safe = expected_boundary + (1 if position.quantity > 0 else -1)
                breach = expected_boundary - (1 if position.quantity > 0 else -1)
                self.assertEqual(evaluate_tiered_position(position, safe, table).margin_status, "above_maintenance")
                self.assertEqual(evaluate_tiered_position(position, breach, table).margin_status, "below_maintenance")

    def test_exact_threshold_and_positions_without_a_positive_boundary(self):
        table = self.snapshot.markets["BTC"].table
        exactly = evaluate_tiered_position(TieredPosition("BTC", 3000, 50000, 1_875_000), 50000, table)
        self.assertEqual(exactly.liquidation_boundary_price, 50000)
        self.assertEqual(exactly.liquidation_boundary_tier.max_leverage, 40)
        self.assertEqual(exactly.margin_status, "at_maintenance")
        long = evaluate_tiered_position(TieredPosition("BTC", 1, 100, 100), 100, table)
        self.assertEqual(long.liquidation_regime, "no_positive_boundary")
        short = evaluate_tiered_position(TieredPosition("BTC", -1, 100, 0, funding_paid=100), 100, table)
        self.assertIsNone(short.liquidation_boundary_price)
        self.assertEqual(short.liquidation_regime, "below_maintenance_at_all_positive_marks")

    def test_invalid_tiers_positions_prices_and_metadata(self):
        for rows in ([], [(1, 2)], [(0, 2), (0, 1)], [(0, 2), (1, 3)], [(0, True)], [(0, 0)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                MarginTable(rows)
        for value in (0, True, "NaN", "1e999999999"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                evaluate_tiered_position(TieredPosition("BTC", 1, 1, 1), value, MarginTable([(0, 40)]))
        with self.assertRaisesRegex(ValueError, "checksum"):
            load_margin_snapshot({**self.document, "metadata": {}})
        self.assertEqual(self.snapshot.markets["XMR"].table.tiers[0].max_leverage, 5)
        self.assertTrue(all(not asset.get("isDelisted", False) for asset in self.document["metadata"]["universe"]
                            if asset["name"] in self.snapshot.markets))

    def test_fetch_metadata_uses_public_post_and_checks_table_mapping(self):
        body = json.dumps({"universe": [{"name": "X", "maxLeverage": 40, "marginTableId": 99}],
                           "marginTables": []}).encode()
        with patch("quantrisk.margin_metadata.urlopen") as open_url:
            response = open_url.return_value.__enter__.return_value
            response.geturl.return_value = INFO_ENDPOINT
            response.read.side_effect = io.BytesIO(body).read
            document = fetch_margin_metadata()
            request = open_url.call_args.args[0]
            self.assertEqual(request.full_url, INFO_ENDPOINT)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data), {"type": "meta"})
        with self.assertRaisesRegex(ValueError, "missing or inconsistent margin table 99"):
            load_margin_snapshot(document)

    def test_snapshot_write_does_not_replace_an_existing_file(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = directory / "meta.json"
        write_new_snapshot(target, self.document)
        with self.assertRaises(FileExistsError):
            write_new_snapshot(target, {})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.document)

    def test_stress_cli_reprices_each_isolated_position(self):
        command = [sys.executable, "-m", "quantrisk", "stress", "--margin-meta", str(META),
                   "--scenario-file", str(SCENARIOS)]
        first = subprocess.check_output(command)
        self.assertEqual(first, subprocess.check_output(command))
        report = json.loads(first)
        selloff, rally = report["scenarios"]
        self.assertEqual(selloff["totals"]["pnl_change"], -8_000_000)
        self.assertGreater(selloff["totals"]["equity"], selloff["totals"]["maintenance_required"])
        self.assertEqual(selloff["breached_symbols"], ["BTC"])
        btc = rally["positions"][0]
        self.assertEqual((btc["tier"]["max_leverage"], btc["maintenance_required"]), (20, 2_175_000))
        self.assertEqual(rally["totals"]["pnl_change"], 6_750_000)

    def test_stress_rejects_missing_or_nonpositive_shocked_marks(self):
        base = json.loads(SCENARIOS.read_text(encoding="utf-8"), parse_float=Decimal)
        for shocks in ({"BTC": 0}, {"BTC": 0, "ETH": -1}, {"BTC": 0, "ETH": 0, "SOL": 0}):
            with self.subTest(shocks=shocks), self.assertRaises(ValueError):
                stress_report(self.snapshot, {**base, "scenarios": [{"name": "invalid", "returns": shocks}]})
        with self.assertRaisesRegex(ValueError, "unexpected field"):
            stress_report(self.snapshot, {**base, "margin_mode": "cross"})
