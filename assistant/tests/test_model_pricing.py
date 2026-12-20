"""Pricing table and budget guard (PHASE_7_PLAN section 8; live price check 19 Dec 2026)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ct_assistant.model.base import Usage
from ct_assistant.model.pricing import (
    PRICES,
    BudgetExceeded,
    CostLedger,
    UnknownModelPrice,
    cost_usd,
)


def test_sonnet_prices_match_the_published_table() -> None:
    price = PRICES["claude-sonnet-5-5"]
    assert price.input_per_mtok == Decimal("2")
    assert price.output_per_mtok == Decimal("10")
    assert price.cache_write_per_mtok == Decimal("2.50")
    assert price.cache_read_per_mtok == Decimal("0.10")


def test_haiku_prices_match_the_published_table() -> None:
    price = PRICES["claude-haiku-5-5"]
    assert price.input_per_mtok == Decimal("0.10")
    assert price.output_per_mtok == Decimal("0.50")
    assert price.cache_write_per_mtok == Decimal("0.125")
    assert price.cache_read_per_mtok == Decimal("0.01")
    assert price.long_prompt_over == 100_000


def test_sonnet_cost_counts_every_token_class() -> None:
    usage = Usage(
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=2_000_000,
    )
    # 1M * 2 + 0.5M * 10 + 1M * 2.50 + 2M * 0.10 = 2 + 5 + 2.5 + 0.2
    assert cost_usd("claude-sonnet-5-5", usage) == Decimal("9.700000")


def test_small_call_costs_fractions_of_a_cent_and_is_quantised() -> None:
    usage = Usage(input_tokens=18_000, output_tokens=2_500)
    # 18000 * 2 / 1e6 + 2500 * 10 / 1e6 = 0.036 + 0.025
    assert cost_usd("claude-sonnet-5-5", usage) == Decimal("0.061000")


def test_haiku_uses_the_standard_tier_up_to_100k_prompt_tokens() -> None:
    usage = Usage(input_tokens=60_000, output_tokens=1_000, cache_read_input_tokens=39_000)
    # prompt = 99,000 tokens, standard tier: 60000*0.10/1e6 + 1000*0.50/1e6 + 39000*0.01/1e6
    assert cost_usd("claude-haiku-5-5", usage) == Decimal("0.006890")


def test_haiku_prompt_over_100k_pays_the_long_tier_even_on_cache_hits() -> None:
    usage = Usage(input_tokens=10_000, output_tokens=1_000, cache_read_input_tokens=100_000)
    # prompt = 110,000 > 100,000: 10000*0.50/1e6 + 1000*2.50/1e6 + 100000*0.05/1e6
    # = 0.005 + 0.0025 + 0.005
    assert cost_usd("claude-haiku-5-5", usage) == Decimal("0.012500")


def test_an_unpriced_model_is_an_error_not_zero() -> None:
    with pytest.raises(UnknownModelPrice):
        cost_usd("claude-unknown-9", Usage(input_tokens=1))


def test_ledger_stops_when_the_budget_is_reached() -> None:
    ledger = CostLedger(budget_usd=Decimal("0.10"))
    assert ledger.charge(Decimal("0.04")) == Decimal("0.04")
    assert ledger.remaining() == Decimal("0.06")
    with pytest.raises(BudgetExceeded) as info:
        ledger.charge(Decimal("0.06"))
    assert info.value.spent_usd == Decimal("0.10")
    assert ledger.spent_usd == Decimal("0.10")


def test_a_negative_charge_is_refused() -> None:
    ledger = CostLedger(budget_usd=Decimal("1"))
    with pytest.raises(ValueError):
        ledger.charge(Decimal("-0.01"))
