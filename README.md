# QuantRisk Engine

A Python library, CLI, and local dashboard for cryptocurrency portfolio risk monitoring. Replay recorded market data, inspect persisted risk snapshots, or stress isolated perpetual positions using a pinned Hyperliquid margin table.

## Dashboard

![QuantRisk dashboard showing a fresh synthetic BTC snapshot, mark history, risk limits, and operations metrics](screenshots/dashboard-overview.png)

[Stale-mark alert](screenshots/dashboard-stale.png) · [Mobile feed-gap view](screenshots/dashboard-mobile-gap.png)

The read-only dashboard at `/dashboard` shows equity, exposure, mark history, risk breaches, and feed status. The chart breaks across recorded gaps. Feed gaps and recoveries describe the selected recording up to the snapshot time. Import counters and calculation durations in `/metrics` describe the running service process.

To try the screenshots' synthetic BTC example, start the API with a separate SQLite file.

```bash
python -m pip install -e '.[service]'
QUANTRISK_DB=results/qr-005/dashboard-demo.sqlite3 \
  python -m uvicorn quantrisk.service:create_app --factory --host 127.0.0.1 --port 8000
```

In another terminal, run `python examples/dashboard_demo.py` and open the printed URL. The snapshot selector switches between fresh data, a feed gap, and a stale mark. Open `http://127.0.0.1:8000/dashboard` for current-time valuation and automatic refresh.

Docker Compose starts the same API and dashboard on localhost and stores SQLite state in a named volume.

```bash
docker compose up --build
```

Run the demo import against a fresh database. Use `docker compose down` to stop the service while retaining its SQLite data.

## Run locally

Requires Python 3.12 or newer. The calculation package, demo, and offline replay need only the standard library at runtime.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
python -m quantrisk demo
```

For an offline source checkout without installation:

```bash
PYTHONPATH=src python3.12 -m unittest discover -s tests -v
PYTHONPATH=src python3.12 -m quantrisk demo
```

The demo writes JSON to standard output. Its prices and return scenarios are **synthetic**, and its values are computed by the same functions covered by the tests.

## Replay a local recording

The bundled **synthetic** BTC example runs from the project directory.

```bash
python -m quantrisk replay examples/synthetic-market.ndjson \
  --position examples/synthetic-position.json --as-of-ms 1767268820000
```

This snapshot uses a 51,000 mark and reports 1,000 USD in unrealized profit. The oracle and last trade appear separately. The position JSON follows `IsolatedPosition`, including signed quantity, entry price, collateral, maintenance rate, and optional booked fees and funding.

`--as-of-ms` selects records by UTC epoch milliseconds of local receipt. Omit it to use the final recorded receipt. Two runs using the same recording, position, limits and snapshot time produce the same output. Use `--max-mark-age-seconds` to change the 30-second default and `--max-leverage` to change the 5× default. `usable_mark` is false for a missing or stale mark or when `mark_freshness` is `awaiting_mark` after a recorded disconnect. During a gap or staleness the last known P&L can still appear for inspection, with a halt reason. A successful replay exit indicates the log was processed. Inspect the JSON for risk breaches.

Try `--as-of-ms 1767268827000` to see the disconnect persist after a trade, or `--as-of-ms 1767268861000` to see the recovered mark age into staleness.

## Capture public Hyperliquid data

```bash
python -m pip install -e '.[live]'
python -m quantrisk live-smoke --symbol BTC --seconds 10 --output btc-capture.ndjson
```

The opt-in smoke command needs only network access. It observes one unprefixed mainnet perpetual on `wss://api.hyperliquid.xyz/ws`, records validated events and feed gaps to a new file, and prints source, interval, and counts as JSON. It exits successfully when it has received all three price types on the current connection and the last mark is at most 30 seconds old. Exit 1 indicates an incomplete smoke check. Ctrl-C closes the socket and preserves the records already written. Use the resulting log with the replay command and a position file for the same symbol. For the live contract conventions, supply collateral and booked cash flows in USDC. [WebSocket endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket) · [Contract specifications](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/contract-specifications)

### Data provenance and ordering

- `activeAssetCtx` supplies `markPx` and `oraclePx`. Its documented asset context includes neither an exchange timestamp nor an event ID. The log stores `null` for both and records local receipt separately. Marks and oracles follow recorded receipt order. Equal prices received at different times can be valid updates. The adapter does not use `midPx` to value positions. [WebSocket subscriptions and schemas](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions) · [Mark price methodology](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/robust-price-indices)
- `trades` supplies the transaction price `px`, exchange time `time`, and `tid`. Replay uses the latest exchange time for last-trade state. For distinct trades stamped at the same time, arrival order resolves ties and repeated IDs are ignored. Older trades remain in the capture for inspection and cannot overwrite the latest trade. [WebSocket subscriptions and schemas](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions)
- Each NDJSON line includes schema version, source, symbol, kind, price, exchange time, trade ID, and local receipt time. The reader expects one symbol and source per log, in nondecreasing receipt order. The capture anchors local receipt time to the machine's UTC clock at start and advances it with a monotonic clock. For marks, age measures time since local receipt. A reconnect records a gap, resubscribes, and uses the next mark to resume risk valuation. Replay exposes the gap without backfilling its prices. [WebSocket connection behavior](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket)
- A capture opens one connection with two subscriptions, sends a heartbeat every 20 seconds, and backs off 3 to 15 seconds between reconnect attempts. Concurrent clients on the same IP share Hyperliquid's published ceilings of 10 connections, 30 new connections per minute, 1,000 subscriptions, and 2,000 messages sent to the venue per minute. [Timeouts and heartbeats](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/timeouts-and-heartbeats) · [Rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits)

## Run the local risk API

Start the service from the project directory. SQLite state defaults to `results/qr-003/portfolio.sqlite3`. Set `QUANTRISK_DB` to use a separate database. The API is intended for a trusted local machine on loopback. [FastAPI response models](https://fastapi.tiangolo.com/tutorial/response-model/)

```bash
python -m pip install -e '.[service]'
python -m uvicorn quantrisk.service:create_app --factory --host 127.0.0.1 --port 8000
```

In a second terminal, this example configures the synthetic BTC position in a fresh database and imports the bundled recording.

```bash
python -c 'import json; from pathlib import Path; print(json.dumps({"expected_revision": 0, "position": json.loads(Path("examples/synthetic-position.json").read_text())}))' |
  curl -fsS -X PUT http://127.0.0.1:8000/position \
    -H 'Content-Type: application/json' --data-binary @-
curl -fsS -X POST http://127.0.0.1:8000/market-events \
  -H 'Content-Type: application/x-ndjson' --data-binary @examples/synthetic-market.ndjson
curl -fsS 'http://127.0.0.1:8000/risk?as_of_ms=1767268820000'
```

The risk response contains `position_revision` and `snapshot`. The latter matches the offline replay for the same position, recording, and snapshot time. With no `as_of_ms` the API uses current UTC time, so historical fixture prices age into staleness. The timestamp filters market receipts. Every query uses the current committed position. OpenAPI is available at `/openapi.json` and the interactive reference at `/docs`.

| Endpoint | Behavior |
| --- | --- |
| `GET /health/live` | Reports whether the process can respond. |
| `GET /health/ready` | Returns 200 when storage is readable and a position exists. It returns 503 when storage is unavailable or the position is missing. |
| `GET /position` | Returns the current position and its revision. |
| `PUT /position` | Uses `expected_revision` from the last read, or `0` for the first write. An identical retry acknowledges the original revision even after later writes. Other stale or skipped revisions return 409. |
| `POST /market-events` | Commits a validated NDJSON batch up to 4 MiB. Retrying an identical normalized batch returns `inserted: false`. Batches continue the existing source, symbol, and receipt order. |
| `GET /risk` | Returns a snapshot with `mark_freshness`, `usable_mark`, and risk breach codes. Missing data, stale data and feed gaps are represented in the snapshot independently of process health. |

Restart the service with the same database to restore the position and recording order. An import for a different source or symbol requires a separate database. The service replays the persisted log on each risk read and is sized for local recordings. Use `python -m pip install -e '.[service,test]'` before running the full test suite, including API recovery tests.

## Stress isolated positions

Run the bundled synthetic BTC and ETH scenarios offline with the versioned mainnet margin tables.

```bash
PYTHONPATH=src python3.12 -m quantrisk stress \
  --margin-meta examples/hyperliquid-mainnet-meta-2026-12-12.json \
  --scenario-file examples/synthetic-isolated-stress.json
```

The scenario file contains one isolated position per symbol, base marks, and any number of named shocks. Each shock supplies one decimal return per symbol. Position inputs use signed base quantity, entry price, and isolated collateral in USDC. Optional `funding_paid` is signed and `fees_paid` is nonnegative. Reported totals summarize the positions, and each position keeps its own collateral and breach status. [Hyperliquid margin tiers](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margin-tiers)

To capture updated public metadata, specify a new output file. The snapshot records UTC retrieval time and a SHA-256 digest of the canonicalized metadata. Keep the snapshot with the result for reproducibility. [Hyperliquid perpetuals metadata](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals#retrieve-perpetuals-metadata-universe-and-margin-tables)

```bash
PYTHONPATH=src python3.12 -m quantrisk margin-meta --output hyperliquid-mainnet-meta-new.json
```

## What is implemented

- Historical VaR using the inverse empirical CDF and Expected Shortfall using the exact fractional tail mass.
- Normal-distribution VaR and Expected Shortfall using the sample standard deviation.
- Portfolio scenario losses from signed dollar exposures and decimal returns.
- A zero-mean EWMA variance forecast.
- Signed linear perpetual P&L, isolated account equity, constant-rate maintenance margin, and an illustrative liquidation threshold.
- Deterministic limit evaluation and a JSON demo.
- Public mark, oracle, and trade capture, plus offline replay through the isolated-position and risk-limit functions.
- A local FastAPI service with SQLite position revisions, idempotent imports, and restart recovery.
- Hyperliquid tiered maintenance, isolated liquidation boundaries, and multi-position stress analysis using pinned metadata.
- A read-only dashboard with feed alerts, operation metrics, and a loopback-only Docker Compose setup.

## Example

```python
from quantrisk.risk import historical_risk

risk = historical_risk([0, 1, 2, 10], confidence=0.625)
assert risk.var == 2
print(risk.expected_shortfall)  # 22 / 3: worst 1.5 observations
```

Losses and risk measures share the input currency. Positive losses mean money lost; negative values mean profit. A confidence level of `0.99` means 99%, and a return of `0.01` means 1%. The horizon is one input observation unless explicitly stated otherwise.

## Results

- The synthetic BTC replay uses a 51,000 mark and returns 1,000 USD in unrealized profit.
- The synthetic BTC/ETH selloff reduces P&L by 8 million USDC from baseline and breaches BTC maintenance. In the rally, BTC crosses into the 20× tier and requires 2.175 million USDC in maintenance.
- The full local suite covers replay, isolated margin, stress scenarios, and SQLite restart recovery. Run it with `python -m pip install -e '.[service,test]'` followed by `python -m unittest discover -s tests -v`.
- QR-006 measures SQLite ingestion, mark valuation, full replay, VaR/ES, and the loopback dashboard request. The [benchmark results](benchmarks/RESULTS.md) contain the raw samples, screenshots, and reproduction commands.

## Limits of this milestone

The demo, replay CLI, and local API use the original constant-rate isolated model. The stress CLI uses tiered maintenance for positions with separate USDC collateral and treats funding and fees as already booked. Its scope ends at static maintenance assessment. Execution, partial fills, and backstop actions occur on the venue. [Hyperliquid liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations)

The demo does not connect to a wallet or place orders. The repository contains independent portfolio work and makes no claim of affiliation with an exchange or employer.
