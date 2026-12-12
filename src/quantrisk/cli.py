"""Offline risk replay and stress analysis, with opt-in public market-data capture."""

import argparse
import json
import random
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .controls import RiskLimits, evaluate_limits
from .hyperliquid import CHANNELS, ENDPOINT, SOURCE, capture_market_data, public_connector
from .margin import IsolatedPosition, evaluate_position
from .margin_metadata import fetch_margin_metadata, load_margin_snapshot, write_new_snapshot
from .market_data import market_symbol
from .portfolio import portfolio_losses
from .replay import replay_report
from .risk import historical_risk, normal_risk
from .stress import stress_report


def demo_report() -> dict:
    seed = 20261204
    rng = random.Random(seed)
    scenarios = []
    for _ in range(512):
        factor = rng.gauss(0, 0.02)
        scenarios.append([
            factor + rng.gauss(0, 0.008),
            1.2 * factor + rng.gauss(0, 0.012),
            1.5 * factor + rng.gauss(0, 0.02),
        ])
    exposures = [45_000.0, -6_000.0, 4_000.0]
    losses = portfolio_losses(scenarios, exposures)
    position = IsolatedPosition("BTC", 0.5, 100_000, 15_000, 0.01, funding_paid=50, fees_paid=10)
    snapshot = evaluate_position(position, 90_000)
    as_of = datetime(2026, 1, 1, tzinfo=timezone.utc)
    breaches = evaluate_limits(
        equity=snapshot.equity, gross_exposure=abs(snapshot.signed_exposure),
        maintenance_required=snapshot.maintenance_required,
        mark_timestamp=as_of - timedelta(seconds=10), now=as_of,
        limits=RiskLimits(max_leverage=4.0),
    )
    return {
        "schema_version": "0.1", "data_kind": "synthetic", "seed": seed,
        "as_of": as_of.isoformat(),
        "units": {"money": "USD", "returns": "decimal", "horizon": "one synthetic scenario step"},
        "scenario_portfolio": {
            "assets": ["BTC", "ETH", "SOL"], "signed_exposures": exposures,
            "historical": asdict(historical_risk(losses, 0.99)),
            "normal": asdict(normal_risk(losses, 0.99)),
        },
        "separate_isolated_position_example": asdict(snapshot),
        "isolated_position_limit_breaches": [asdict(breach) for breach in breaches],
        "limitations": [
            "All prices and returns are synthetic; this is not market evidence.",
            "Scenario P&L is linear with fixed exposures, excluding fees and funding.",
            "The isolated example uses constant-rate maintenance, not exchange tiers or cross margin.",
            "The scenario portfolio and isolated example are separate demonstrations.",
            "Risk-limit decisions do not submit or cancel orders.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("demo", help="Print a reproducible synthetic risk report as JSON")
    replay = subcommands.add_parser("replay", help="Value an isolated position from a local NDJSON log")
    replay.add_argument("recording", type=Path)
    replay.add_argument("--position", type=Path, required=True, help="JSON IsolatedPosition inputs")
    replay.add_argument("--as-of-ms", type=int, help="UTC epoch milliseconds (default: last recorded receipt)")
    replay.add_argument("--max-mark-age-seconds", type=float, default=RiskLimits().max_mark_age_seconds)
    replay.add_argument("--max-leverage", type=float, default=RiskLimits().max_leverage)
    smoke = subcommands.add_parser("live-smoke", help="Opt in to a bounded public Hyperliquid capture")
    smoke.add_argument("--symbol", default="BTC", help="Unprefixed perpetual coin name (default: BTC)")
    smoke.add_argument("--seconds", type=int, default=10, help="Capture duration between 1 and 300 seconds")
    smoke.add_argument("--output", type=Path, required=True, help="New NDJSON file (will not overwrite)")
    metadata = subcommands.add_parser("margin-meta", help="Fetch and pin public Hyperliquid mainnet margin tables")
    metadata.add_argument("--output", type=Path, required=True, help="New JSON snapshot file (will not overwrite)")
    stress = subcommands.add_parser("stress", help="Reprice isolated positions using pinned margin tables")
    stress.add_argument("--margin-meta", type=Path, required=True, help="Versioned mainnet metadata snapshot")
    stress.add_argument("--scenario-file", type=Path, required=True, help="JSON positions, base marks and shocks")
    args = parser.parse_args(argv)

    status = 0
    try:
        if args.command == "demo":
            report = demo_report()
        elif args.command == "replay":
            with args.position.open(encoding="utf-8") as position_file:
                position = IsolatedPosition(**json.load(position_file))
            limits = RiskLimits(max_leverage=args.max_leverage, max_mark_age_seconds=args.max_mark_age_seconds)
            with args.recording.open(encoding="utf-8") as recording:
                report = replay_report(recording, position, as_of_ms=args.as_of_ms, limits=limits)
        elif args.command == "live-smoke":
            market_symbol(args.symbol)
            if not 1 <= args.seconds <= 300:
                raise ValueError("capture duration must be between 1 and 300 seconds")
            try:
                connector = public_connector()
            except ImportError as exc:
                raise ValueError("live-smoke requires the live extra: python -m pip install -e '.[live]'") from exc
            with args.output.open("x", encoding="utf-8", newline="\n") as recording:
                result = capture_market_data(recording, args.symbol, args.seconds, open_connection=connector)
            report = {
                "endpoint": ENDPOINT, "source": SOURCE, "symbol": args.symbol,
                "channels": CHANNELS, "output": str(args.output), **asdict(result), "success": result.success,
            }
            status = 130 if result.interrupted else int(not result.success)
        elif args.command == "margin-meta":
            document = fetch_margin_metadata()
            snapshot = load_margin_snapshot(document)
            write_new_snapshot(args.output, document)
            report = {**snapshot.provenance(), "active_markets": len(snapshot.markets), "output": str(args.output)}
        else:
            with args.margin_meta.open(encoding="utf-8") as metadata_file:
                snapshot = load_margin_snapshot(json.load(metadata_file))
            with args.scenario_file.open(encoding="utf-8") as scenario_file:
                report = stress_report(snapshot, json.load(scenario_file, parse_float=Decimal))
        payload = json.dumps(report, indent=2, allow_nan=False)
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(payload)
    return status
