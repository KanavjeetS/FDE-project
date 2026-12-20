"""The eval budget guard (CT_EVAL_BUDGET_USD; PHASE_7_PLAN stop rules, section 8).

Before each model call the runner asks `admit`, which prices the call at its worst case (every
input token at the cache-write rate, and the full max_tokens as output) and refuses if the spend so
far plus that worst case would reach the budget. So the run stops before it exceeds the budget,
not after. `charge` then records the real cost from the usage the API returned.

Costs come from ct_assistant.model.pricing (one price table for the whole package).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Final

from ct_assistant.model.base import Usage
from ct_assistant.model.pricing import BudgetExceeded, CostLedger, cost_usd

BUDGET_ENV: Final = "CT_EVAL_BUDGET_USD"
DEFAULT_BUDGET_USD: Final = Decimal("20")
_CHARS_PER_TOKEN: Final = 2  # a deliberate over-estimate for JSON-heavy prompts


def budget_from_env(environ: Mapping[str, str]) -> Decimal:
    """The budget in USD: the variable, or the default when it is unset or empty. A value that is
    not a positive, finite decimal is refused with the variable's name only."""
    raw = environ.get(BUDGET_ENV, "")
    if raw == "":
        return DEFAULT_BUDGET_USD
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{BUDGET_ENV} must be a positive decimal amount in USD") from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{BUDGET_ENV} must be a positive decimal amount in USD")
    return value


def worst_case_usd(model: str, *, prompt_chars: int, max_tokens: int) -> Decimal:
    """The most one call can cost: every prompt token at the cache-write rate, plus max_tokens."""
    tokens = prompt_chars // _CHARS_PER_TOKEN + 1
    return cost_usd(model, Usage(cache_creation_input_tokens=tokens, output_tokens=max_tokens))


class EvalBudget:
    """The running spend of one eval run, with a pre-call check."""

    def __init__(self, budget_usd: Decimal) -> None:
        if not budget_usd.is_finite() or budget_usd <= 0:
            raise ValueError("the eval budget must be a positive amount")
        self._ledger = CostLedger(budget_usd=budget_usd)

    @property
    def spent(self) -> Decimal:
        return self._ledger.spent_usd

    @property
    def remaining(self) -> Decimal:
        return self._ledger.remaining()

    def admit(self, model: str, *, prompt_chars: int, max_tokens: int) -> Decimal:
        """Refuse before a call if its worst case would take the spend to the budget or past it.
        Returns the worst case. Raises BudgetExceeded and changes nothing."""
        worst = worst_case_usd(model, prompt_chars=prompt_chars, max_tokens=max_tokens)
        if self.spent + worst >= self._ledger.budget_usd:
            raise BudgetExceeded(self.spent, self._ledger.budget_usd)
        return worst

    def charge(self, model: str, usage: Usage) -> Decimal:
        """Record the real cost of a finished call. Reaching the budget stops the run."""
        return self._ledger.charge(cost_usd(model, usage))
