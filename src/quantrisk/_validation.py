"""Small shared validation helpers, with explicit rejection of nonfinite inputs."""

import math
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from fractions import Fraction

DecimalInput = int | float | str | Decimal | Fraction


def exact_decimal(value: DecimalInput, name: str) -> Fraction:
    """Interpret decimal inputs without binary rounding at tier boundaries."""
    if isinstance(value, Fraction):
        return value
    if type(value) not in (int, float, str, Decimal):
        raise ValueError(f"{name} must be a finite decimal")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a finite decimal") from exc
    if not number.is_finite():
        raise ValueError(f"{name} must be a finite decimal")
    if number.is_zero():
        return Fraction(0)
    if abs(number.adjusted()) > 300 or len(number.as_tuple().digits) > 128:
        raise ValueError(f"{name} exceeds the supported decimal range")
    return Fraction(number)


def finite_number(value: object, name: str) -> float:
    if isinstance(value, (str, bytes, bool)):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def sample(values: Iterable[float], name: str = "losses", minimum: int = 1) -> tuple[float, ...]:
    try:
        result = tuple(finite_number(value, name) for value in values)
    except TypeError as exc:
        raise ValueError(f"{name} must be an iterable of finite numbers") from exc
    if len(result) < minimum:
        raise ValueError(f"{name} requires at least {minimum} observations")
    return result


def confidence_level(value: float) -> float:
    result = finite_number(value, "confidence")
    if not 0.0 < result < 1.0:
        raise ValueError("confidence must be strictly between 0 and 1")
    return result


def checked_sum(values: Iterable[float], name: str) -> float:
    try:
        result = math.fsum(values)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} exceeded finite floating-point range") from exc
    return finite_number(result, name)
