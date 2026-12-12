"""Toy constant-rate isolated margin for linear perpetuals.

This omits exchange tiers/deductions, cross margin, liquidation fees, execution
and oracle mechanics. It is not a Hyperliquid account or liquidation replica.
"""

from dataclasses import dataclass

from ._validation import finite_number


@dataclass(frozen=True)
class IsolatedPosition:
    symbol: str
    quantity: float
    entry_price: float
    collateral: float
    maintenance_rate: float
    funding_paid: float = 0.0
    fees_paid: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("symbol must be a nonempty string")
        for field in ("quantity", "entry_price", "collateral", "maintenance_rate", "funding_paid", "fees_paid"):
            object.__setattr__(self, field, finite_number(getattr(self, field), field))
        if self.quantity == 0:
            raise ValueError("quantity must be nonzero; closed positions are excluded")
        if self.entry_price <= 0 or self.collateral < 0 or self.fees_paid < 0:
            raise ValueError("entry_price must be positive; collateral and fees must be nonnegative")
        if not 0 <= self.maintenance_rate < 1:
            raise ValueError("maintenance_rate must be in [0,1)")


@dataclass(frozen=True)
class PositionRisk:
    symbol: str
    quantity: float
    mark_price: float
    signed_exposure: float
    unrealized_pnl: float
    equity: float
    maintenance_required: float
    margin_utilization: float | None
    leverage: float | None
    liquidation_price: float | None
    liquidation_regime: str
    margin_breached: bool


def liquidation_price(position: IsolatedPosition) -> float | None:
    """Solve equity(P) = maintenance(P) with booked fees/funding in collateral.

    P = (q*entry - effective_collateral)/(q - m*abs(q)). None means there is no
    positive boundary, not necessarily that the position is safe. For a short
    with sufficiently negative effective collateral it is breached everywhere.
    Positive funding_paid is paid; negative funding_paid is funding received.
    """
    effective = finite_number(position.collateral - position.fees_paid - position.funding_paid, "effective collateral")
    # Per-unit form reduces unnecessary overflow and is algebraically identical.
    per_unit_collateral = finite_number(effective / abs(position.quantity), "collateral per unit")
    if position.quantity > 0:
        price = (position.entry_price - per_unit_collateral) / (1 - position.maintenance_rate)
    else:
        price = (position.entry_price + per_unit_collateral) / (1 + position.maintenance_rate)
    price = finite_number(price, "liquidation boundary")
    return price if price > 0 else None


def evaluate_position(position: IsolatedPosition, mark_price: float) -> PositionRisk:
    mark = finite_number(mark_price, "mark_price")
    if mark <= 0:
        raise ValueError("mark_price must be positive")
    exposure = finite_number(position.quantity * mark, "signed exposure")
    pnl = finite_number(position.quantity * (mark - position.entry_price), "unrealized P&L")
    equity = finite_number(position.collateral + pnl - position.fees_paid - position.funding_paid, "equity")
    maintenance = finite_number(abs(exposure) * position.maintenance_rate, "maintenance")
    boundary = liquidation_price(position)
    regime = "finite_boundary" if boundary is not None else (
        "no_positive_boundary" if position.quantity > 0 else "breached_at_all_positive_marks"
    )
    # Compare prices at the analytic boundary to make equality deterministic:
    # separately rounded equity and maintenance can disagree by a few ulps.
    breached = (
        (mark <= boundary if position.quantity > 0 else mark >= boundary)
        if boundary is not None else position.quantity < 0
    )
    return PositionRisk(
        symbol=position.symbol, quantity=position.quantity, mark_price=mark,
        signed_exposure=exposure, unrealized_pnl=pnl, equity=equity,
        maintenance_required=maintenance,
        margin_utilization=finite_number(maintenance / equity, "margin utilization") if equity > 0 else None,
        leverage=finite_number(abs(exposure) / equity, "leverage") if equity > 0 else None,
        liquidation_price=boundary, liquidation_regime=regime,
        margin_breached=breached,
    )
