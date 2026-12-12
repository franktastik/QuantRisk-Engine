"""Deterministic risk-limit decisions; these do not execute or cancel orders."""

from dataclasses import dataclass
from datetime import datetime, timezone

from ._validation import finite_number


@dataclass(frozen=True)
class RiskLimits:
    max_leverage: float = 5.0
    max_mark_age_seconds: float = 30.0

    def __post_init__(self) -> None:
        for name in ("max_leverage", "max_mark_age_seconds"):
            object.__setattr__(self, name, finite_number(getattr(self, name), name))
        if self.max_leverage <= 0 or self.max_mark_age_seconds < 0:
            raise ValueError("max_leverage must be positive and max_mark_age_seconds nonnegative")


@dataclass(frozen=True)
class RiskBreach:
    code: str
    severity: str
    message: str


def evaluate_limits(
    *, equity: float, gross_exposure: float, maintenance_required: float,
    mark_timestamp: datetime, now: datetime, limits: RiskLimits = RiskLimits(),
) -> tuple[RiskBreach, ...]:
    equity = finite_number(equity, "equity")
    gross = finite_number(gross_exposure, "gross_exposure")
    maintenance = finite_number(maintenance_required, "maintenance_required")
    if gross < 0 or maintenance < 0:
        raise ValueError("gross_exposure and maintenance_required must be nonnegative")
    for value in (mark_timestamp, now):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware datetime objects")
    # Subtract UTC instants: same-zone datetime subtraction otherwise measures
    # wall time and ignores the repeated hour's fold at a DST transition.
    age = (now.astimezone(timezone.utc) - mark_timestamp.astimezone(timezone.utc)).total_seconds()
    breaches = []
    if age < 0:
        breaches.append(RiskBreach("FUTURE_MARK", "halt", "Mark timestamp is in the future."))
    elif age > limits.max_mark_age_seconds:
        breaches.append(RiskBreach("STALE_MARK", "halt", "Mark is older than the configured maximum."))
    if equity <= 0:
        breaches.append(RiskBreach("NONPOSITIVE_EQUITY", "halt", "Equity is zero or negative."))
    elif gross / equity > limits.max_leverage:
        breaches.append(RiskBreach("LEVERAGE_LIMIT", "halt", "Gross exposure/equity exceeds the leverage limit."))
    if maintenance > 0 and equity <= maintenance:
        breaches.append(RiskBreach("MAINTENANCE_BREACH", "halt", "Equity is at or below maintenance margin."))
    return tuple(breaches)
