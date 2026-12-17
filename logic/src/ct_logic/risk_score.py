"""Supplier risk arithmetic (Phase 4, task 4.6; PHASE_4_PLAN §3.12, L26). Pure, no database.

Rate factors are empirical-Bayes shrinkage towards the population rate m with prior strength k;
the lead factor shrinks the lead ratio towards 1 with prior strength k. Contributions are rounded
half-up to two places and the score is their sum.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_TWO_PLACES: Final = Decimal("0.01")
_PRIOR_LEAD_RATIO: Final = Decimal(1)


def _clamp(value: Decimal) -> Decimal:
    return min(max(value, _ZERO), _ONE)


def smoothed_rate(e: int, n: int, m: Decimal, k: int) -> Decimal:
    """(e + m*k) / (n + k): e events in n opportunities, shrunk towards the rate m."""
    alpha = m * k
    beta = (_ONE - m) * k
    return (Decimal(e) + alpha) / (Decimal(n) + alpha + beta)


def rate_factor(r: Decimal, m: Decimal) -> Decimal:
    """clamp((r / m - 1) / 2, 0, 1); 0 when the population rate m is 0."""
    if m == 0:
        return _ZERO
    return _clamp((r / m - _ONE) / 2)


def lead_factor(ratio: Decimal | None, n: int, k: int) -> Decimal:
    """clamp(shrunk - 1, 0, 1) with shrunk = (n * ratio + k * 1) / (n + k); 0 without a ratio."""
    if ratio is None:
        return _ZERO
    shrunk = (n * ratio + k * _PRIOR_LEAD_RATIO) / (n + k)
    return _clamp(shrunk - _ONE)


def score(
    inputs: Mapping[str, Decimal],
    weights: Mapping[str, int],
) -> tuple[Decimal, dict[str, Decimal]]:
    """The score (sum of contributions) and each factor's contribution, rounded to two places."""
    contributions: dict[str, Decimal] = {}
    for factor, weight in weights.items():
        raw = Decimal(weight) * inputs[factor]
        contributions[factor] = raw.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    total = sum(contributions.values(), _ZERO)
    return total, contributions


def band(score: Decimal, bands: Mapping[str, int]) -> Literal["GREEN", "AMBER", "RED"]:
    """RED from bands["RED"], AMBER from bands["AMBER"], otherwise GREEN."""
    if score >= bands["RED"]:
        return "RED"
    if score >= bands["AMBER"]:
        return "AMBER"
    return "GREEN"
