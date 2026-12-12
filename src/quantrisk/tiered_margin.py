"""Tiered maintenance and liquidation boundaries for isolated linear perps."""

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from typing import Literal

from ._validation import DecimalInput, exact_decimal
from .market_data import market_symbol


@dataclass(frozen=True)
class MarginTier:
    lower_bound: Fraction
    max_leverage: int
    maintenance_rate: Fraction
    maintenance_deduction: Fraction


@dataclass(frozen=True, init=False)
class MarginTable:
    tiers: tuple[MarginTier, ...]

    def __init__(self, levels: Iterable[tuple[DecimalInput, int]]):
        tiers = []
        deduction = Fraction(0)
        for raw_bound, leverage in levels:
            bound = exact_decimal(raw_bound, "tier lower bound")
            if type(leverage) is not int or leverage < 1:
                raise ValueError("tier max leverage must be a positive integer")
            rate = Fraction(1, 2 * leverage)
            if tiers:
                prior = tiers[-1]
                if bound <= prior.lower_bound or leverage > prior.max_leverage:
                    raise ValueError("tier bounds must rise and leverage must not increase")
                deduction += bound * (rate - prior.maintenance_rate)
            elif bound != 0:
                raise ValueError("the first tier must start at zero")
            tiers.append(MarginTier(bound, leverage, rate, deduction))
        if not tiers:
            raise ValueError("margin table must contain at least one tier")
        object.__setattr__(self, "tiers", tuple(tiers))

    def tier_at(self, notional: DecimalInput) -> MarginTier:
        value = exact_decimal(notional, "notional")
        if value < 0:
            raise ValueError("notional must be nonnegative")
        for lower, upper in pairwise(self.tiers):
            if value <= upper.lower_bound:
                return lower
        return self.tiers[-1]


@dataclass(frozen=True, init=False)
class TieredPosition:
    symbol: str
    quantity: Fraction
    entry_price: Fraction
    collateral: Fraction
    funding_paid: Fraction
    fees_paid: Fraction

    def __init__(
        self, symbol: str, quantity: DecimalInput, entry_price: DecimalInput,
        collateral: DecimalInput, funding_paid: DecimalInput = 0, fees_paid: DecimalInput = 0,
    ) -> None:
        object.__setattr__(self, "symbol", market_symbol(symbol))
        values = {"quantity": quantity, "entry_price": entry_price, "collateral": collateral,
                  "funding_paid": funding_paid, "fees_paid": fees_paid}
        for field, value in values.items():
            object.__setattr__(self, field, exact_decimal(value, field))
        if self.quantity == 0 or self.entry_price <= 0 or self.collateral < 0 or self.fees_paid < 0:
            raise ValueError("quantity must be nonzero, entry price positive, and collateral and fees nonnegative")


@dataclass(frozen=True)
class TieredPositionRisk:
    symbol: str
    quantity: Fraction
    mark_price: Fraction
    signed_exposure: Fraction
    unrealized_pnl: Fraction
    effective_collateral: Fraction
    equity: Fraction
    maintenance_required: Fraction
    margin_excess: Fraction
    tier: MarginTier
    margin_status: Literal["above_maintenance", "at_maintenance", "below_maintenance"]
    liquidation_boundary_price: Fraction | None
    liquidation_boundary_tier: MarginTier | None
    liquidation_regime: Literal["finite_boundary", "no_positive_boundary", "below_maintenance_at_all_positive_marks"]


def evaluate_tiered_position(
    position: TieredPosition, mark_price: DecimalInput, table: MarginTable,
) -> TieredPositionRisk:
    mark = exact_decimal(mark_price, "mark_price")
    if mark <= 0:
        raise ValueError("mark_price must be positive")
    size = abs(position.quantity)
    side = 1 if position.quantity > 0 else -1
    exposure = position.quantity * mark
    pnl = position.quantity * (mark - position.entry_price)
    effective = position.collateral - position.funding_paid - position.fees_paid
    equity = effective + pnl
    tier = table.tier_at(abs(exposure))
    maintenance = abs(exposure) * tier.maintenance_rate - tier.maintenance_deduction
    excess = equity - maintenance
    if excess == 0:
        status = "at_maintenance"
    else:
        status = "above_maintenance" if excess > 0 else "below_maintenance"

    # Equity at notional N is zero_mark_equity + side * N.
    # Its difference from maintenance is monotone across the continuous tiers.
    zero_mark_equity = effective - position.quantity * position.entry_price
    boundary = None
    boundary_tier = None
    regime = "no_positive_boundary" if side == 1 else "below_maintenance_at_all_positive_marks"
    upper_tiers = (*table.tiers[1:], None)
    for candidate_tier, upper in zip(table.tiers, upper_tiers, strict=True):
        candidate = -(zero_mark_equity + candidate_tier.maintenance_deduction) / (
            side - candidate_tier.maintenance_rate
        )
        if candidate > candidate_tier.lower_bound and (upper is None or candidate <= upper.lower_bound):
            boundary = candidate / size
            boundary_tier = candidate_tier
            regime = "finite_boundary"
            break

    return TieredPositionRisk(
        symbol=position.symbol, quantity=position.quantity, mark_price=mark, signed_exposure=exposure,
        unrealized_pnl=pnl, effective_collateral=effective,
        equity=equity, maintenance_required=maintenance, margin_excess=excess, tier=tier,
        margin_status=status, liquidation_boundary_price=boundary,
        liquidation_boundary_tier=boundary_tier, liquidation_regime=regime,
    )
