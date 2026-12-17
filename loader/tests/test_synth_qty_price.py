"""Task 3.9, generator B1 (spec §2.4, §2.7): quantity and unit price split (pure core)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ct_loader.synth.common import draw
from ct_loader.synth.qty_price import NAME, VERSION, gr_split, split

SEED = "test-seed-b1"


def _net(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def test_name_and_version() -> None:
    assert NAME == "qty_price"
    assert VERSION == "1"


def test_split_is_exact_for_10000_values() -> None:
    for i in range(10_000):
        cents = 1 + int(draw(SEED, "nets", "1", str(i)) * 2_000_000)
        net = _net(cents)
        quantity, price = split(net, draw(SEED, NAME, VERSION, str(i)))
        assert quantity >= 1
        assert quantity * price == net
        if quantity > 1:
            assert price >= Decimal("0.50")


def test_zero_net_gives_one_unit_at_zero() -> None:
    quantity, price = split(Decimal("0.00"), 0.5)
    assert quantity == 1
    assert price == Decimal("0.00")


def test_negative_net_is_passed_through_as_one_unit() -> None:
    assert split(Decimal("-5.00"), 0.5) == (1, Decimal("-5.00"))


def test_prime_cents_gives_one_unit_for_any_draw() -> None:
    for u in (0.0, 0.3, 0.5, 0.99):
        quantity, price = split(_net(10_007), u)
        assert quantity == 1
        assert price == Decimal("100.07")


def test_split_is_a_function_of_net_and_draw() -> None:
    assert split(Decimal("1234.56"), 0.42) == split(Decimal("1234.56"), 0.42)


def test_split_refuses_more_than_two_decimals() -> None:
    with pytest.raises(ValueError, match="two decimal places"):
        split(Decimal("1.234"), 0.5)


def test_gr_split_examples() -> None:
    assert gr_split(5, 2) == [3, 2]
    assert gr_split(1, 3) == [1, 0, 0]


def test_gr_split_sums_to_quantity_and_is_even() -> None:
    for quantity in range(0, 60):
        for receipts in range(1, 7):
            parts = gr_split(quantity, receipts)
            assert len(parts) == receipts
            assert sum(parts) == quantity
            assert max(parts) - min(parts) <= 1
            assert all(part >= 0 for part in parts)


def test_gr_split_refuses_no_receipts() -> None:
    with pytest.raises(ValueError, match="at least one receipt"):
        gr_split(5, 0)


def test_gr_split_refuses_negative_quantity() -> None:
    with pytest.raises(ValueError, match="negative"):
        gr_split(-1, 2)
