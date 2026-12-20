"""The eval budget guard: CT_EVAL_BUDGET_USD refuses a call before the spend passes it (7.10)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ct_assistant.evals.budget import (
    DEFAULT_BUDGET_USD,
    EvalBudget,
    budget_from_env,
    worst_case_usd,
)
from ct_assistant.model.base import Usage
from ct_assistant.model.pricing import BudgetExceeded, cost_usd


def test_default_budget_is_twenty_dollars_when_unset() -> None:
    assert budget_from_env({}) == DEFAULT_BUDGET_USD == Decimal("20")


def test_budget_is_read_as_a_decimal() -> None:
    assert budget_from_env({"CT_EVAL_BUDGET_USD": "5.50"}) == Decimal("5.50")


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "NaN", "Infinity"])
def test_a_bad_budget_is_refused_without_echoing_the_value(bad: str) -> None:
    with pytest.raises(ValueError) as caught:
        budget_from_env({"CT_EVAL_BUDGET_USD": bad})
    assert "CT_EVAL_BUDGET_USD" in str(caught.value)
    assert bad not in str(caught.value)


def test_worst_case_prices_every_input_token_at_the_cache_write_rate() -> None:
    worst = worst_case_usd("claude-haiku-5-5", prompt_chars=40_000, max_tokens=1_000)
    expected = cost_usd(
        "claude-haiku-5-5",
        Usage(cache_creation_input_tokens=40_000 // 2 + 1, output_tokens=1_000),
    )
    assert worst == expected
    assert worst > cost_usd("claude-haiku-5-5", Usage(input_tokens=20_001, output_tokens=1_000))


def test_admit_refuses_before_the_call_when_the_worst_case_would_pass_the_budget() -> None:
    budget = EvalBudget(Decimal("0.01"))
    with pytest.raises(BudgetExceeded):
        budget.admit("claude-sonnet-5-5", prompt_chars=200_000, max_tokens=8_000)
    assert budget.spent == Decimal("0")


def test_admit_passes_within_budget_and_charge_records_the_real_cost() -> None:
    budget = EvalBudget(Decimal("20"))
    budget.admit("claude-sonnet-5-5", prompt_chars=8_000, max_tokens=2_000)
    usage = Usage(input_tokens=4_000, output_tokens=500)
    charged = budget.charge("claude-sonnet-5-5", usage)
    assert charged == cost_usd("claude-sonnet-5-5", usage)
    assert budget.spent == charged
    assert budget.remaining == Decimal("20") - charged


def test_admit_counts_what_was_already_spent() -> None:
    budget = EvalBudget(Decimal("1"))
    budget.charge("claude-haiku-5-5", Usage(output_tokens=1_000_000))  # 0.50 USD
    with pytest.raises(BudgetExceeded):
        budget.admit("claude-haiku-5-5", prompt_chars=2_000_000, max_tokens=1_000_000)


def test_charge_that_reaches_the_budget_stops_the_run() -> None:
    budget = EvalBudget(Decimal("0.50"))
    with pytest.raises(BudgetExceeded):
        budget.charge("claude-haiku-5-5", Usage(output_tokens=1_000_000))
