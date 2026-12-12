"""One-period risk in the units of the supplied losses, with no zero floor.

Losses are minus P&L. Historical VaR is the inverse empirical CDF, not an
interpolated sample quantile. ES integrates the worst (1-confidence) mass,
including a fractional boundary observation. A negative result denotes gain.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from math import exp, pi, sqrt
from statistics import NormalDist, fmean, stdev

from ._validation import checked_sum, confidence_level, finite_number, sample


@dataclass(frozen=True)
class TailRisk:
    var: float
    expected_shortfall: float
    confidence: float
    observations: int


def historical_risk(losses: Iterable[float], confidence: float = 0.99) -> TailRisk:
    """Return exact empirical VaR and fractional-tail ES for equal-weight data.

    Decimal arithmetic only determines the order-statistic index and tail mass,
    preventing e.g. 100 * 0.07 floating-point rounding from selecting rank 8.
    Loss arithmetic remains float. This is a sample estimate, not a guarantee.
    """
    data = sorted(sample(losses))
    level = confidence_level(confidence)
    n = len(data)
    decimal_level = Decimal(str(level))
    rank = int((decimal_level * n).to_integral_value(rounding=ROUND_CEILING))
    tail_mass = (Decimal(1) - decimal_level) * n
    whole = int(tail_mass)
    fraction = float(tail_mass - whole)
    denominator = float(tail_mass)
    descending = data[::-1]
    # Normalize before adding to avoid overflow of a sum whose mean is finite.
    terms = [value / denominator for value in descending[:whole]]
    if fraction:
        terms.append(descending[whole] * (fraction / denominator))
    es = checked_sum(terms, "expected shortfall")
    return TailRisk(data[rank - 1], es, level, n)


def normal_risk(losses: Iterable[float], confidence: float = 0.99) -> TailRisk:
    """Fit a normal loss distribution using sample mean and sample SD (ddof=1)."""
    data = sample(losses, minimum=2)
    try:
        mean, volatility = fmean(data), stdev(data)
    except (OverflowError, ValueError) as exc:
        raise ValueError("normal fit exceeded finite floating-point range") from exc
    return normal_risk_from_moments(mean, volatility, confidence, observations=len(data))


def normal_risk_from_moments(
    mean: float,
    volatility: float,
    confidence: float = 0.99,
    *,
    observations: int = 0,
) -> TailRisk:
    """Normal loss VaR/ES from mean and standard deviation (not variance).

    observations is descriptive metadata; 0 means no sample count is supplied.
    The caller determines estimation, units and forecast horizon.
    """
    level = confidence_level(confidence)
    mean = finite_number(mean, "mean")
    volatility = finite_number(volatility, "volatility")
    if volatility < 0:
        raise ValueError("volatility must be nonnegative")
    if isinstance(observations, bool) or not isinstance(observations, int) or observations < 0:
        raise ValueError("observations must be a nonnegative integer")
    z = NormalDist().inv_cdf(level)
    density = exp(-0.5 * z * z) / sqrt(2 * pi)
    var = finite_number(mean + volatility * z, "VaR")
    es = finite_number(mean + volatility * density / (1 - level), "expected shortfall")
    return TailRisk(var, es, level, observations)
