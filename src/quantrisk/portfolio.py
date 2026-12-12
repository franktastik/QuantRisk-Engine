"""Linear, fixed-current-exposure scenario losses and zero-mean EWMA."""

from collections.abc import Iterable, Sequence

from ._validation import checked_sum, finite_number, sample


def portfolio_losses(
    return_scenarios: Iterable[Sequence[float]], exposures: Sequence[float]
) -> tuple[float, ...]:
    """Loss = -sum(signed current dollar exposure * asset simple return).

    Every row uses the same asset order as exposures. A short has negative
    exposure. Exposures need not sum to equity; leverage and hedges are allowed.
    Returns are decimal simple returns >= -1. Fees/funding/nonlinear instruments
    and changing intra-scenario holdings are not modelled here.
    """
    amounts = sample(exposures, "exposures")
    result = []
    for row in return_scenarios:
        returns = sample(row, "scenario returns")
        if len(returns) != len(amounts):
            raise ValueError("each scenario must match the exposure dimension")
        if any(value < -1 for value in returns):
            raise ValueError("simple returns cannot be below -1")
        result.append(checked_sum((-e * r for e, r in zip(amounts, returns)), "portfolio loss"))
    if not result:
        raise ValueError("return_scenarios requires at least one scenario")
    return tuple(result)


def ewma_forecast_variance(
    returns: Iterable[float], *, initial_variance: float, decay: float = 0.94
) -> float:
    """Next-period zero-mean variance after observing the supplied history.

    Recursion: v_next = decay*v + (1-decay)*r*r. initial_variance must be
    estimated using information available before the first supplied return.
    0.94 is an illustrative baseline, not a calibrated crypto parameter.
    Empty history returns the explicitly supplied initialization.
    """
    variance = finite_number(initial_variance, "initial_variance")
    decay = finite_number(decay, "decay")
    if variance < 0 or not 0 <= decay < 1:
        raise ValueError("initial_variance must be >=0 and decay must be in [0,1)")
    for value in returns:
        value = finite_number(value, "return")
        variance = finite_number(decay * variance + (1 - decay) * value * value, "EWMA variance")
    return variance
