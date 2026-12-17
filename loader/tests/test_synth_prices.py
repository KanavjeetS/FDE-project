"""Price generator B6 (Phase 3, task 3.9; spec §2.4 row B6, §2.7).

Pure core only: the before/after pair for one Change Price event. The SQL writes are exercised by
tests/smoke/test_synth_live.py (task C1).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ct_loader.synth import prices

SEED = "20261213"
KEY = "evt.bpi.2:1.0005"


def test_before_is_the_previous_net_per_unit_and_after_is_the_events_own() -> None:
    pair = prices.price_pair(
        SEED,
        KEY,
        quantity=4,
        p=Decimal("2.00"),
        prev_net=Decimal("100.00"),
        net=Decimal("120.00"),
    )
    assert pair.before == Decimal("25.00")
    assert pair.after == Decimal("30.00")
    assert pair.invented is False
    assert pair.no_prev is False


def test_a_first_event_uses_the_unit_price_as_before() -> None:
    pair = prices.price_pair(
        SEED, KEY, quantity=2, p=Decimal("7.50"), prev_net=None, net=Decimal("16.00")
    )
    assert pair.before == Decimal("7.50")
    assert pair.after == Decimal("8.00")
    assert pair.no_prev is True


def test_equal_before_and_after_are_invented_with_a_change_of_at_least_one_cent() -> None:
    for i in range(200):
        pair = prices.price_pair(
            SEED,
            f"evt.bpi.case.{i:04d}",
            quantity=1,
            p=Decimal("10.00"),
            prev_net=Decimal("10.00"),
            net=Decimal("10.00"),
        )
        assert pair.invented is True
        assert pair.before == Decimal("10.00")
        assert abs(pair.after - pair.before) >= Decimal("0.01")
        # d lies in [-0.10, 0.20), so the invented price stays in [9.00, 12.00).
        assert Decimal("9.00") <= pair.after < Decimal("12.00")


def test_a_real_change_is_never_invented() -> None:
    pair = prices.price_pair(
        SEED,
        KEY,
        quantity=1,
        p=Decimal("10.00"),
        prev_net=Decimal("10.00"),
        net=Decimal("11.00"),
    )
    assert pair.invented is False
    assert pair.after == Decimal("11.00")


def test_the_pair_is_deterministic() -> None:
    first = prices.price_pair(
        SEED, KEY, quantity=1, p=Decimal("3.00"), prev_net=None, net=Decimal("3.00")
    )
    again = prices.price_pair(
        SEED, KEY, quantity=1, p=Decimal("3.00"), prev_net=None, net=Decimal("3.00")
    )
    assert first == again


def test_money_rounds_half_to_even_to_cents() -> None:
    assert prices.money(Decimal("2.345")) == Decimal("2.34")
    assert prices.money(Decimal("2.355")) == Decimal("2.36")
    assert prices.money(Decimal("1")) == Decimal("1.00")


def test_a_non_positive_quantity_is_refused() -> None:
    with pytest.raises(ValueError, match="quantity"):
        prices.price_pair(SEED, KEY, quantity=0, p=Decimal("1.00"), prev_net=None, net=Decimal("1"))
