"""Supplier risk arithmetic (Phase 4, task 4.6; PHASE_4_PLAN §3.12, L26). Pure functions only."""

from decimal import Decimal

import pytest

from ct_logic import config
from ct_logic import risk_score as rs

CFG, _ = config.load()
BANDS = dict(CFG.risk.bands)
M = Decimal("0.01")
K = 100


def test_smoothed_rate_with_no_events_is_the_population_rate() -> None:
    assert rs.smoothed_rate(0, 0, Decimal("0.1"), 100) == Decimal("0.1")


def test_smoothed_rate_shrinks_one_of_one_towards_the_population() -> None:
    assert rs.smoothed_rate(1, 1, M, K) == Decimal(2) / Decimal(101)


def test_smoothed_rate_of_a_large_supplier() -> None:
    assert rs.smoothed_rate(15, 500, M, K) == Decimal(16) / Decimal(600)


def test_rate_factor_of_one_bad_po_out_of_one() -> None:
    factor = rs.rate_factor(rs.smoothed_rate(1, 1, M, K), M)
    assert factor.quantize(Decimal("0.000001")) == Decimal("0.490099")


def test_one_bad_po_contributes_five_eighty_eight_at_weight_twelve() -> None:
    factor = rs.rate_factor(rs.smoothed_rate(1, 1, M, K), M)
    _, contributions = rs.score({"duplicate": factor}, {"duplicate": 12})
    assert contributions == {"duplicate": Decimal("5.88")}


def test_the_large_supplier_outranks_the_single_bad_po() -> None:
    factor = rs.rate_factor(rs.smoothed_rate(15, 500, M, K), M)
    _, contributions = rs.score({"duplicate": factor}, {"duplicate": 12})
    assert contributions == {"duplicate": Decimal("10.00")}


def test_a_clean_supplier_with_fifty_items_scores_zero() -> None:
    factor = rs.rate_factor(rs.smoothed_rate(0, 50, M, K), M)
    assert factor == Decimal(0)


def test_no_population_rate_gives_factor_zero() -> None:
    assert rs.rate_factor(Decimal("0.5"), Decimal(0)) == Decimal(0)


def test_lead_factor_without_a_ratio_is_zero() -> None:
    assert rs.lead_factor(None, 0, 10) == Decimal(0)


def test_lead_factor_shrinks_the_ratio_towards_one() -> None:
    # (10 * 2 + 10 * 1) / (10 + 10) = 1.5, so the factor is 0.5
    assert rs.lead_factor(Decimal(2), 10, 10) == Decimal("0.5")


def test_lead_factor_with_no_items_is_zero() -> None:
    assert rs.lead_factor(Decimal(3), 0, 10) == Decimal(0)


def test_score_is_the_sum_of_rounded_contributions() -> None:
    total, contributions = rs.score(
        {"a": Decimal("0.49009900990099"), "b": Decimal("0.5")}, {"a": 12, "b": 10}
    )
    assert contributions == {"a": Decimal("5.88"), "b": Decimal("5.00")}
    assert total == Decimal("10.88")


def test_score_needs_a_factor_for_every_weight() -> None:
    with pytest.raises(KeyError, match="b"):
        rs.score({"a": Decimal("0.5")}, {"a": 12, "b": 10})


@pytest.mark.parametrize(
    ("score", "band"),
    [
        ("59.99", "AMBER"),
        ("60", "RED"),
        ("29.99", "GREEN"),
        ("30", "AMBER"),
    ],
)
def test_bands_are_green_below_30_amber_below_60_red_from_60(score: str, band: str) -> None:
    assert rs.band(Decimal(score), BANDS) == band
