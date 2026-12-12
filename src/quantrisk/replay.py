"""Deterministic mark-to-market and risk controls over a recorded feed."""

from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

from .controls import RiskBreach, RiskLimits, evaluate_limits
from .margin import IsolatedPosition, evaluate_position
from .market_data import PRICE_KINDS, MarketEvent, as_datetime, read_events, timestamp_ms


@dataclass
class ReplayTrace:
    marks: deque[tuple[int, float, bool]] = field(default_factory=lambda: deque(maxlen=120))
    recoveries: int = 0


def _position_risk(
    position: IsolatedPosition, mark: MarketEvent | None, as_of_ms: int,
    limits: RiskLimits, gap_since_mark: bool,
) -> dict:
    snapshot = None
    age_seconds = None
    freshness = "missing"
    breaches = []
    if gap_since_mark:
        breaches.append(RiskBreach("FEED_GAP", "halt", "A new mark is required after a feed gap."))
    if mark is None:
        breaches.append(RiskBreach("MISSING_MARK", "halt", "No mark was received by the snapshot time."))
    else:
        snapshot = evaluate_position(position, mark.price)
        age_seconds = (as_of_ms - mark.received_at_ms) / 1_000
        decisions = evaluate_limits(
            equity=snapshot.equity, gross_exposure=abs(snapshot.signed_exposure),
            maintenance_required=snapshot.maintenance_required,
            mark_timestamp=as_datetime(mark.received_at_ms), now=as_datetime(as_of_ms), limits=limits,
        )
        breaches.extend(decisions)
        if any(breach.code == "STALE_MARK" for breach in decisions):
            freshness = "stale"
        else:
            freshness = "awaiting_mark" if gap_since_mark else "fresh"
    return {
        "mark_freshness": freshness,
        "mark_age_seconds": age_seconds,
        "mark_age_basis": "local_receipt" if mark is not None else None,
        "gap_since_mark": gap_since_mark,
        "usable_mark": freshness == "fresh",
        "isolated_position_risk": asdict(snapshot) if snapshot is not None else None,
        "risk_limit_breaches": [asdict(breach) for breach in breaches],
    }


def replay_report(
    recording: Iterable[str], position: IsolatedPosition, *, as_of_ms: int | None = None,
    limits: RiskLimits = RiskLimits(),
    trace: ReplayTrace | None = None,
) -> dict:
    """Use recorded receipt order and an explicit or log-derived snapshot time."""
    if as_of_ms is not None:
        timestamp_ms(as_of_ms, "as_of_ms")
    latest = {}
    trade_ids_at_latest_time = set()
    source = None
    last_receipt = None
    gap_since_mark = False
    counts = dict(applied_prices=0, duplicate_prices=0, out_of_order_trades=0, disconnects=0)
    for event in read_events(recording):
        if event.symbol != position.symbol:
            raise ValueError(f"recording symbol {event.symbol} does not match position {position.symbol}")
        source = event.source
        if as_of_ms is not None and event.received_at_ms > as_of_ms:
            continue
        last_receipt = event.received_at_ms
        if event.kind == "disconnect":
            gap_since_mark = True
            counts["disconnects"] += 1
            continue

        previous = latest.get(event.kind)
        if event.kind == "trade":
            if previous is not None and event.exchange_time_ms < previous.exchange_time_ms:
                counts["out_of_order_trades"] += 1
                continue
            if previous is None or event.exchange_time_ms > previous.exchange_time_ms:
                trade_ids_at_latest_time.clear()
            if event.trade_id in trade_ids_at_latest_time:
                counts["duplicate_prices"] += 1
                continue
            trade_ids_at_latest_time.add(event.trade_id)
        elif event == previous:
            counts["duplicate_prices"] += 1
            continue

        latest[event.kind] = event
        counts["applied_prices"] += 1
        if event.kind == "mark":
            if trace is not None:
                trace.marks.append((event.received_at_ms, event.price, gap_since_mark))
                trace.recoveries += int(gap_since_mark)
            gap_since_mark = False

    if as_of_ms is None:
        if last_receipt is None:
            raise ValueError("empty event log requires an explicit --as-of-ms")
        as_of_ms = last_receipt

    return {
        "schema_version": 1,
        "as_of_ms": as_of_ms,
        "source": source,
        "symbol": position.symbol,
        "units": {
            "money": {"synthetic": "USD", "hyperliquid-mainnet": "USDC"}.get(source),
            "price": "quote units per base unit",
            "position_size": "base units",
        },
        "prices": {kind: asdict(latest[kind]) if kind in latest else None for kind in PRICE_KINDS},
        "events": counts,
        **_position_risk(position, latest.get("mark"), as_of_ms, limits, gap_since_mark),
    }
