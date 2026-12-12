"""Deterministic stress scenarios across independently collateralized positions."""

from dataclasses import asdict
from fractions import Fraction

from ._validation import exact_decimal, finite_number
from .margin_metadata import MarginSnapshot, MarketMargin
from .tiered_margin import TieredPosition, evaluate_tiered_position


def _numeric_json(record: dict) -> dict:
    result = {}
    for key, value in record.items():
        if isinstance(value, dict):
            value = _numeric_json(value)
        elif isinstance(value, Fraction):
            number = finite_number(value, key)
            if value and number == 0:
                raise ValueError(f"{key} is too small to represent in the report")
            value = number
        result[key] = value
    return result


def _valuation(
    positions: list[TieredPosition], marks: dict[str, Fraction],
    baseline_marks: dict[str, Fraction], markets: dict[str, MarketMargin],
) -> dict:
    assessments = []
    breached_symbols = []
    total_pnl = total_equity = total_maintenance = total_pnl_change = Fraction(0)
    for position in positions:
        symbol = position.symbol
        market = markets[symbol]
        risk = evaluate_tiered_position(position, marks[symbol], market.table)
        pnl_change = position.quantity * (risk.mark_price - baseline_marks[symbol])
        if risk.margin_status == "below_maintenance":
            breached_symbols.append(symbol)
        total_pnl += risk.unrealized_pnl
        total_equity += risk.equity
        total_maintenance += risk.maintenance_required
        total_pnl_change += pnl_change
        assessments.append(_numeric_json({**asdict(risk), "margin_table_id": market.table_id, "pnl_change": pnl_change}))
    return {
        "positions": assessments,
        "breached_symbols": breached_symbols,
        "totals": _numeric_json({
            "unrealized_pnl": total_pnl, "equity": total_equity,
            "maintenance_required": total_maintenance, "pnl_change": total_pnl_change,
        }),
    }


def _symbol_values(values: object, markets: dict[str, MarketMargin], name: str) -> dict[str, Fraction]:
    if not isinstance(values, dict) or values.keys() != markets.keys():
        raise ValueError(f"{name} must supply exactly one value for each position symbol")
    return {symbol: exact_decimal(values[symbol], f"{name} for {symbol}") for symbol in markets}


def stress_report(snapshot: MarginSnapshot, specification: object) -> dict:
    if not isinstance(specification, dict) or type(specification.get("schema_version")) is not int or specification["schema_version"] != 1:
        raise ValueError("unsupported stress specification schema version")
    if specification.keys() - {"schema_version", "positions", "base_marks", "scenarios"}:
        raise ValueError("unexpected field in isolated stress specification")
    raw_positions = specification.get("positions")
    scenarios = specification.get("scenarios", [])
    if not isinstance(raw_positions, list) or not raw_positions or not isinstance(scenarios, list):
        raise ValueError("provide a nonempty positions array and an optional scenarios array")
    try:
        positions = [TieredPosition(**payload) for payload in raw_positions]
    except TypeError as exc:
        raise ValueError(f"invalid isolated position: {exc}") from exc
    markets = {}
    for position in positions:
        symbol = position.symbol
        if symbol in markets:
            raise ValueError(f"duplicate isolated position for {symbol}")
        if symbol not in snapshot.markets:
            raise ValueError(f"{symbol} is not active in the pinned margin metadata")
        markets[symbol] = snapshot.markets[symbol]
    marks = _symbol_values(specification.get("base_marks"), markets, "base_marks")
    baseline = _valuation(positions, marks, marks, markets)

    names = set()
    outcomes = []
    for scenario in scenarios:
        if not isinstance(scenario, dict) or scenario.keys() != {"name", "returns"}:
            raise ValueError("scenario must contain name and returns")
        name = scenario.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("scenario names must be nonempty and unique")
        names.add(name)
        returns = _symbol_values(scenario.get("returns"), markets, f"returns in {name}")
        if any(value <= -1 for value in returns.values()):
            raise ValueError(f"returns in {name} must be greater than -1 to keep marks positive")
        shocked = {symbol: mark * (1 + returns[symbol]) for symbol, mark in marks.items()}
        outcomes.append({"name": name, "returns": _numeric_json(returns), **_valuation(positions, shocked, marks, markets)})
    return {
        "schema_version": 1,
        "margin_model": "hyperliquid_tiered_isolated",
        "margin_metadata": snapshot.provenance(),
        "units": {"money": "USDC", "price": "quote units per base unit", "returns": "decimal"},
        "baseline": baseline,
        "scenarios": outcomes,
    }
