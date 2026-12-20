"""Per-call cost and the eval budget guard (PHASE_7_PLAN section 8, decision D1 and stop rules).

Prices are USD per million tokens, from the Claude API pricing page read on 19 Dec 2026. The
5-minute cache write is the rate used for every write (the usage block does not split TTLs here).
Bedrock prices differ by platform; a Bedrock run is costed with these rates and marked as such.
A model without a price is an error, never a zero cost.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from ct_assistant.model.base import Usage

_MTOK: Final = Decimal("1000000")
_QUANT: Final = Decimal("0.000001")


class UnknownModelPrice(ValueError):
    """The model has no row in the pricing table."""


class BudgetExceeded(RuntimeError):
    """The summed cost reached the budget. `spent_usd` is the total so far."""

    def __init__(self, spent_usd: Decimal, budget_usd: Decimal) -> None:
        super().__init__(f"eval budget reached: {spent_usd} of {budget_usd} USD spent")
        self.spent_usd = spent_usd
        self.budget_usd = budget_usd


@dataclass(frozen=True)
class Price:
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_write_per_mtok: Decimal
    cache_read_per_mtok: Decimal
    long_prompt_over: int | None = None
    long_input_per_mtok: Decimal | None = None
    long_output_per_mtok: Decimal | None = None
    long_cache_write_per_mtok: Decimal | None = None
    long_cache_read_per_mtok: Decimal | None = None


PRICES: Final[Mapping[str, Price]] = {
    "claude-sonnet-5-5": Price(
        input_per_mtok=Decimal("2"),
        output_per_mtok=Decimal("10"),
        cache_write_per_mtok=Decimal("2.50"),
        cache_read_per_mtok=Decimal("0.10"),
    ),
    # Prompts over 100,000 tokens (cache reads and writes included) pay the long tier.
    "claude-haiku-5-5": Price(
        input_per_mtok=Decimal("0.10"),
        output_per_mtok=Decimal("0.50"),
        cache_write_per_mtok=Decimal("0.125"),
        cache_read_per_mtok=Decimal("0.01"),
        long_prompt_over=100_000,
        long_input_per_mtok=Decimal("0.50"),
        long_output_per_mtok=Decimal("2.50"),
        long_cache_write_per_mtok=Decimal("0.625"),
        long_cache_read_per_mtok=Decimal("0.05"),
    ),
}


def _rates(price: Price, long_tier: bool) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """(input, output, cache write, cache read) per MTok for the tier that applies."""
    long_rates = (
        price.long_input_per_mtok,
        price.long_output_per_mtok,
        price.long_cache_write_per_mtok,
        price.long_cache_read_per_mtok,
    )
    if long_tier and all(rate is not None for rate in long_rates):
        return (
            _required(long_rates[0]),
            _required(long_rates[1]),
            _required(long_rates[2]),
            _required(long_rates[3]),
        )
    return (
        price.input_per_mtok,
        price.output_per_mtok,
        price.cache_write_per_mtok,
        price.cache_read_per_mtok,
    )


def _required(rate: Decimal | None) -> Decimal:
    if rate is None:
        raise UnknownModelPrice("incomplete price row")
    return rate


def cost_usd(model: str, usage: Usage) -> Decimal:
    """The cost of one call in USD, rounded to six decimal places."""
    price = PRICES.get(model)
    if price is None:
        raise UnknownModelPrice(f"no price for model {model!r}")
    long_tier = (
        price.long_prompt_over is not None and usage.prompt_tokens() > price.long_prompt_over
    )
    rate_in, rate_out, rate_write, rate_read = _rates(price, long_tier)
    total = (
        Decimal(usage.input_tokens) * rate_in
        + Decimal(usage.output_tokens) * rate_out
        + Decimal(usage.cache_creation_input_tokens) * rate_write
        + Decimal(usage.cache_read_input_tokens) * rate_read
    ) / _MTOK
    return total.quantize(_QUANT, rounding=ROUND_HALF_UP)


@dataclass
class CostLedger:
    """Adds up call costs and stops the run at the budget (CT_EVAL_BUDGET_USD)."""

    budget_usd: Decimal
    spent_usd: Decimal = field(default=Decimal("0"))

    def charge(self, cost: Decimal) -> Decimal:
        if cost < 0:
            raise ValueError("a cost cannot be negative")
        self.spent_usd += cost
        if self.spent_usd >= self.budget_usd:
            raise BudgetExceeded(self.spent_usd, self.budget_usd)
        return self.spent_usd

    def remaining(self) -> Decimal:
        return max(self.budget_usd - self.spent_usd, Decimal("0"))
