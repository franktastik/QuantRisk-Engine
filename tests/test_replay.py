import io
import json
import subprocess
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

from quantrisk.margin import IsolatedPosition
from quantrisk.market_data import MarketEvent, read_events, write_event
from quantrisk.replay import replay_report


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "synthetic-market.ndjson"
POSITION_FILE = ROOT / "examples" / "synthetic-position.json"
BASE_MS = 1767268800000


class ReplayTests(unittest.TestCase):
    position = IsolatedPosition("BTC", 1, 50_000, 15_000, 0.01)

    def report(self, offset_ms=None):
        as_of = BASE_MS + offset_ms if offset_ms is not None else None
        with FIXTURE.open(encoding="utf-8") as recording:
            return replay_report(recording, self.position, as_of_ms=as_of)

    def test_fixture_replays_byte_for_byte_via_cli(self):
        command = [
            sys.executable, "-m", "quantrisk", "replay", str(FIXTURE),
            "--position", str(POSITION_FILE), "--as-of-ms", str(BASE_MS + 20_000),
        ]
        first = subprocess.check_output(command)
        self.assertEqual(first, subprocess.check_output(command))
        report = json.loads(first)
        self.assertEqual(report, self.report(20_000))
        self.assertEqual(report["source"], "synthetic")
        self.assertEqual(report["units"]["money"], "USD")
        self.assertEqual(report["isolated_position_risk"]["unrealized_pnl"], 1_000)
        self.assertEqual(report["isolated_position_risk"]["maintenance_required"], 510)
        self.assertEqual({kind: price["price"] for kind, price in report["prices"].items()}, {
            "mark": 51_000, "oracle": 50_975, "trade": 51_200,
        })
        self.assertEqual(report["mark_age_seconds"], 10)
        self.assertEqual(report["mark_age_basis"], "local_receipt")
        self.assertEqual(report["mark_freshness"], "fresh")
        self.assertEqual(report["events"], dict(
            applied_prices=4, duplicate_prices=1, out_of_order_trades=1, disconnects=0,
        ))

    def test_replay_cutoff_missing_gap_recovered_and_stale(self):
        missing = self.report(9_000)
        self.assertIsNone(missing["isolated_position_risk"])
        self.assertEqual(missing["mark_freshness"], "missing")
        self.assertEqual(missing["risk_limit_breaches"][0]["code"], "MISSING_MARK")
        gap = self.report(27_000)
        self.assertEqual(gap["prices"]["trade"]["price"], 51_250)
        self.assertEqual(gap["mark_freshness"], "awaiting_mark")
        self.assertFalse(gap["usable_mark"])
        self.assertEqual(gap["risk_limit_breaches"][0]["code"], "FEED_GAP")
        recovered = self.report()
        self.assertEqual(recovered["as_of_ms"], BASE_MS + 30_000)
        self.assertEqual(recovered["mark_age_seconds"], 0)
        self.assertTrue(recovered["usable_mark"])
        self.assertTrue(self.report(60_000)["usable_mark"])
        stale = self.report(60_001)
        self.assertFalse(stale["usable_mark"])
        self.assertEqual(stale["mark_freshness"], "stale")
        self.assertEqual(stale["risk_limit_breaches"][0]["code"], "STALE_MARK")

    def test_same_exchange_time_trade_ties_follow_first_seen_order(self):
        log = io.StringIO()
        for offset_ms, trade_id, price in [(1, 7, 51_100), (2, 1, 51_200), (3, 7, 51_100)]:
            write_event(log, MarketEvent(
                "trade", "BTC", "synthetic", BASE_MS + offset_ms, price, BASE_MS, trade_id,
            ))
        log.seek(0)
        report = replay_report(log, self.position)
        self.assertEqual(report["prices"]["trade"]["price"], 51_200)
        self.assertEqual(report["events"]["duplicate_prices"], 1)
        self.assertFalse(report["usable_mark"])

    def test_log_rejects_bad_schema_malformed_and_mixed_records(self):
        valid = asdict(MarketEvent("mark", "BTC", "synthetic", 100, 51_000))
        for invalid in (
            "{not JSON}\n", json.dumps(valid), json.dumps({**valid, "schema_version": 2}) + "\n",
            json.dumps({**valid, "schema_version": True}) + "\n",
            json.dumps({**valid, "exchange_time_ms": 99}) + "\n",
            json.dumps({**valid, "price": float("inf")}) + "\n",
            json.dumps({**valid, "symbol": "ETH"}) + "\n",
            json.dumps({**valid, "source": "hyperliquid-mainnet"}) + "\n",
            json.dumps({**valid, "received_at_ms": 99}) + "\n",
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "event log line 2"):
                list(read_events(io.StringIO(json.dumps(valid) + "\n" + invalid)))

    def test_position_must_match_stream_and_empty_log_needs_as_of(self):
        with FIXTURE.open(encoding="utf-8") as recording, self.assertRaisesRegex(ValueError, "does not match"):
            replay_report(recording, IsolatedPosition("ETH", 1, 1_000, 500, 0.01))
        with self.assertRaisesRegex(ValueError, "empty event log"):
            replay_report(io.StringIO(), self.position)
        self.assertEqual(replay_report(io.StringIO(), self.position, as_of_ms=0)["mark_freshness"], "missing")
