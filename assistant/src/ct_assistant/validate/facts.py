"""Re-read each fact from the database and compare its value and provenance (PHASE_7_PLAN D5)."""

from __future__ import annotations

from decimal import Decimal

from ct_assistant.schema import Fact
from ct_assistant.tools.base import ToolContext
from ct_assistant.tools.reader import read_object
from ct_assistant.validate.numbers import parse_decimal
from ct_assistant.validate.types import Violation


def same_value(stored: str | None, claimed: str) -> bool:
    """Equal as text, equal as a number to the cent, or a date the stored timestamp starts with."""
    if stored is None:
        return claimed in {"", "null"}
    if stored == claimed:
        return True
    if len(claimed) == 10 and stored.startswith(claimed + "T"):
        return True
    left = parse_decimal(stored)
    right = parse_decimal(claimed)
    return left is not None and right is not None and left == right


def check_fact(ctx: ToolContext, fact: Fact, where: str) -> tuple[str | None, list[Violation]]:
    """The stored value of a fact, if it verifies, and the violations found while checking it."""
    obj = read_object(ctx, fact.object_key)
    if obj is None or fact.field not in obj["fields"]:
        return None, [Violation("FACT_NOT_FOUND", fact.id, where)]
    entry = obj["fields"][fact.field]
    stored = entry["value"]
    violations: list[Violation] = []
    if not same_value(stored, fact.value):
        violations.append(Violation("FACT_VALUE_MISMATCH", fact.id, where))
    if entry["provenance_class"] != fact.provenance_class:
        violations.append(Violation("FACT_PROVENANCE_MISMATCH", fact.id, where))
    if violations:
        return None, violations
    return ("" if stored is None else stored), []


def as_decimals(values: list[str]) -> tuple[Decimal, ...]:
    """The numeric values among the given texts, at cent precision."""
    found = (parse_decimal(value) for value in values)
    return tuple(number for number in found if number is not None)
