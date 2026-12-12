import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

if find_spec("fastapi") is None or find_spec("httpx2") is None:
    raise unittest.SkipTest("service tests require the service and test extras")

from fastapi.testclient import TestClient

from quantrisk.margin import IsolatedPosition
from quantrisk.replay import replay_report
from quantrisk.service import NDJSON, create_app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
RECORDING = (EXAMPLES / "synthetic-market.ndjson").read_bytes()
POSITION = json.loads((EXAMPLES / "synthetic-position.json").read_text(encoding="utf-8"))
BASE_MS = 1767268800000


class PortfolioServiceTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "portfolio.sqlite3"

    def client(self):
        return TestClient(create_app(self.db), base_url="http://127.0.0.1")

    def put(self, client, expected_revision=0, **changes):
        return client.put("/position", json={
            "expected_revision": expected_revision, "position": {**POSITION, **changes},
        })

    def upload(self, client, recording=RECORDING):
        return client.post("/market-events", content=recording, headers={"Content-Type": NDJSON})

    def risk(self, client, offset):
        response = client.get("/risk", params={"as_of_ms": BASE_MS + offset})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_api_matches_cli_and_feed_status_is_independent_of_readiness(self):
        with self.client() as client:
            self.assertEqual(client.get("/health/live").json(), {"status": "live"})
            not_ready = client.get("/health/ready")
            self.assertEqual(not_ready.status_code, 503)
            self.assertEqual(not_ready.json()["reason"], "position_missing")
            self.assertEqual(client.get("/risk").status_code, 404)

            first = self.put(client)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["revision"], 1)
            self.assertEqual(self.risk(client, 20_000)["snapshot"]["mark_freshness"], "missing")

            imported = self.upload(client)
            self.assertEqual(imported.status_code, 200, imported.text)
            self.assertEqual(imported.json()["records"], 10)
            with (EXAMPLES / "synthetic-market.ndjson").open(encoding="utf-8") as source:
                expected = replay_report(source, IsolatedPosition(**POSITION), as_of_ms=BASE_MS + 20_000)
            self.assertEqual(self.risk(client, 20_000), {"position_revision": 1, "snapshot": expected})

            breach = client.get("/risk", params={"as_of_ms": BASE_MS + 20_000, "max_leverage": 2}).json()["snapshot"]
            self.assertTrue(breach["usable_mark"])
            self.assertEqual(breach["risk_limit_breaches"][0]["code"], "LEVERAGE_LIMIT")
            with patch("quantrisk.service.time.time_ns", return_value=(BASE_MS + 61_000) * 1_000_000):
                stale = client.get("/risk").json()["snapshot"]
            self.assertEqual(stale["mark_freshness"], "stale")
            self.assertFalse(stale["usable_mark"])
            self.assertEqual(client.get("/health/ready").json(), {
                "ready": True, "reason": "ready", "position_revision": 1,
            })

    def test_restart_recovers_gap_order_and_idempotency_then_accepts_fresh_mark(self):
        lines = RECORDING.splitlines(keepends=True)
        gap_batch, rest = b"".join(lines[:8]), b"".join(lines[8:])
        with self.client() as client:
            self.assertEqual(self.put(client).status_code, 200)
            first_import = self.upload(client, gap_batch).json()
            self.assertTrue(first_import["inserted"])
            before_restart = self.risk(client, 27_000)
            snapshot = before_restart["snapshot"]
            self.assertEqual(snapshot["mark_freshness"], "awaiting_mark")
            self.assertEqual(snapshot["prices"]["trade"]["price"], 51_250)
            self.assertEqual(snapshot["events"]["out_of_order_trades"], 1)
            self.assertEqual(snapshot["events"]["duplicate_prices"], 1)

        with self.client() as restarted:
            self.assertEqual(self.risk(restarted, 27_000), before_restart)
            reformatted = "".join(json.dumps(json.loads(line), sort_keys=True) + "\n" for line in lines[:8])
            self.assertEqual(self.upload(restarted, reformatted).json(), {**first_import, "inserted": False})
            self.assertTrue(self.upload(restarted, rest).json()["inserted"])
            self.assertFalse(self.upload(restarted, gap_batch).json()["inserted"])
            recovered = self.risk(restarted, 31_000)["snapshot"]
            self.assertEqual(recovered["mark_freshness"], "fresh")
            self.assertTrue(recovered["usable_mark"])
            self.assertEqual(recovered["isolated_position_risk"]["unrealized_pnl"], 1_000)

    def test_concurrent_position_writes_and_retry_of_superseded_revision(self):
        with self.client() as client:
            original = self.put(client).json()
            with ThreadPoolExecutor(max_workers=2) as pool:
                writes = list(pool.map(lambda value: self.put(client, 1, collateral=value), [16_000, 17_000]))
            self.assertEqual(sorted(write.status_code for write in writes), [200, 409])
            winner = next(write.json() for write in writes if write.status_code == 200)
            self.assertEqual(winner["revision"], 2)
            self.assertEqual(client.get("/position").json(), winner)
        with self.client() as restarted:
            self.assertEqual(self.put(restarted).json(), original)
            self.assertEqual(restarted.get("/position").json(), winner)
            self.assertEqual(self.put(restarted, 0, quantity=2).status_code, 409)
            self.assertEqual(self.put(restarted, 3).status_code, 409)
            self.assertEqual(self.risk(restarted, 20_000)["position_revision"], 2)

    def test_invalid_or_conflicting_import_rolls_back_whole_batch(self):
        lines = RECORDING.splitlines(keepends=True)
        with self.client() as client:
            self.assertEqual(self.put(client).status_code, 200)
            self.assertEqual(self.upload(client, lines[0] + b"bad line\n").status_code, 422)
            self.assertEqual(self.risk(client, 20_000)["snapshot"]["mark_freshness"], "missing")
            self.assertEqual(self.upload(client, lines[0].replace(b'"BTC"', b'"ETH"')).status_code, 409)
            self.assertEqual(self.upload(client).status_code, 200)
            before = self.risk(client, 31_000)
            self.assertEqual(self.upload(client, lines[0]).status_code, 409)
            other_source = lines[-1].replace(b'"synthetic"', b'"hyperliquid-mainnet"')
            self.assertEqual(self.upload(client, other_source).status_code, 409)
            self.assertEqual(self.put(client, 1, symbol="ETH").status_code, 409)
            self.assertEqual(self.risk(client, 31_000), before)

    def test_request_validation_and_local_host_guard(self):
        with self.client() as client:
            self.assertEqual(self.put(client, quantity=True).status_code, 422)
            self.assertEqual(self.put(client, quantity=0).status_code, 422)
            nonfinite = json.dumps({"expected_revision": 0, "position": {**POSITION, "quantity": float("nan")}})
            self.assertEqual(client.put("/position", content=nonfinite, headers={
                "Content-Type": "application/json",
            }).status_code, 422)
            self.assertEqual(client.get("/position").status_code, 404)
            self.assertEqual(client.post("/market-events", content=RECORDING).status_code, 415)
            self.assertEqual(self.upload(client, b"\xff").status_code, 422)
            with patch("quantrisk.service.MAX_IMPORT_BYTES", 2):
                self.assertEqual(self.upload(client).status_code, 413)
            self.assertEqual(client.get("/health/live", headers={"Host": "untrusted.example"}).status_code, 400)
            schema = client.get("/openapi.json").json()
            self.assertIn("RiskResponse", schema["components"]["schemas"])
            self.assertIn(NDJSON, schema["paths"]["/market-events"]["post"]["requestBody"]["content"])

    def test_unavailable_database_does_not_change_liveness_or_recreate_state(self):
        with self.client() as client:
            self.assertEqual(self.put(client).status_code, 200)
            self.db.rename(self.db.with_suffix(".offline"))
            self.assertEqual(client.get("/health/live").status_code, 200)
            ready = client.get("/health/ready")
            self.assertEqual(ready.status_code, 503)
            self.assertEqual(ready.json()["reason"], "storage_unavailable")
            with self.assertLogs("quantrisk.service", level="WARNING"):
                self.assertEqual(client.get("/risk").status_code, 503)
            self.assertFalse(self.db.exists())

    def test_refuses_to_initialize_an_unrelated_database(self):
        connection = sqlite3.connect(self.db)
        try:
            connection.execute("CREATE TABLE original (data TEXT)")
            connection.commit()
            with self.assertRaisesRegex(ValueError, "non-QuantRisk SQLite database"):
                with self.client():
                    pass
            names = connection.execute("SELECT name FROM sqlite_schema").fetchall()
            self.assertEqual(names, [("original",)])
        finally:
            connection.close()

    def test_dashboard_returns_the_replay_snapshot_and_mark_recoveries(self):
        with self.client() as client:
            page = client.get("/dashboard")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Risk overview", page.text)
            self.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
            for asset in ("dashboard.css", "dashboard.js", "chart.js"):
                self.assertEqual(client.get(f"/dashboard-assets/{asset}").status_code, 200)
            self.assertEqual(client.get("/dashboard/data").status_code, 404)
            self.assertEqual(self.put(client).status_code, 200)
            self.assertEqual(self.upload(client).status_code, 200)

            for offset, state, recoveries, marks in (
                (20_000, "fresh", 0, [[BASE_MS + 10_000, 51_000, False]]),
                (27_000, "awaiting_mark", 0, [[BASE_MS + 10_000, 51_000, False]]),
                (61_000, "stale", 1, [[BASE_MS + 10_000, 51_000, False], [BASE_MS + 30_000, 51_000, True]]),
            ):
                with self.subTest(state=state):
                    response = client.get("/dashboard/data", params={"as_of_ms": BASE_MS + offset})
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    dashboard = response.json()
                    self.assertEqual(dashboard["snapshot"], self.risk(client, offset)["snapshot"])
                    self.assertEqual(dashboard["snapshot"]["mark_freshness"], state)
                    self.assertEqual(dashboard["marks"], marks)
                    self.assertEqual(dashboard["recovered_gaps"], recoveries)

    def test_operations_counters_distinguish_commits_retries_and_failures(self):
        with self.client() as client:
            self.assertEqual(self.put(client).status_code, 200)
            self.assertEqual(self.upload(client).status_code, 200)
            self.assertEqual(self.upload(client).status_code, 200)
            self.assertEqual(self.upload(client, b"wrong\n").status_code, 422)
            self.assertEqual(client.get("/dashboard/data", params={"as_of_ms": -1}).status_code, 422)
            self.risk(client, 20_000)
            metrics = client.get("/metrics").json()
            self.assertGreater(metrics.pop("last_calculation_ms"), 0)
            self.assertEqual(metrics, {
                "imported_batches": 1, "imported_records": 10, "duplicate_batches": 1,
                "import_failures": 1, "risk_calculations": 1, "risk_failures": 1,
            })
