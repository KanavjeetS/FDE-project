"""Re-read each fact from the database and compare its value and provenance (PHASE_7_PLAN D5)."""

from __future__ import annotations

from decimal import Decimal

from ct_assistant.schema import Fact
from ct_assistant.tools.base import ToolContext
from ct_assistant.tools.reader import read_object
from ct_assistant.validate.numbers import parse_decimal
from ct_assistant.validate.types import Violation


def same_value(stored: str | None, claimed: str) -> bool:
    """Compare exact numbers without erasing percent units, or a date to its timestamp."""
    if stored is None:
        return claimed in {"", "null"}
    if stored == claimed:
        return True
    if len(claimed) == 10 and stored.startswith(claimed + "T"):
        return True
    if stored.strip().endswith("%") != claimed.strip().endswith("%"):
        return False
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
    if (
        fact.field.endswith("_eur")
        and fact.unit is not None
        and fact.unit.strip().casefold() not in {"eur", "€"}
    ):
        violations.append(Violation("FACT_UNIT_MISMATCH", fact.id, where))
    if entry["provenance_class"] != fact.provenance_class:
        violations.append(Violation("FACT_PROVENANCE_MISMATCH", fact.id, where))
    if violations:
        return None, violations
    return ("" if stored is None else stored), []


def as_decimals(values: list[str]) -> tuple[Decimal, ...]:
    """The numeric values among the given texts, at source precision."""
    found = (parse_decimal(value) for value in values)
    return tuple(number for number in found if number is not None)


def percent_sources(
    cited: list[tuple[Fact, str]],
) -> tuple[tuple[Decimal, ...], tuple[tuple[Decimal, ...], ...]]:
    """Unit metadata comes from the field or stored value, never the model-written unit.
    Repeating a fact under another id must not create a two-fact ratio.
    """
    percent: list[Decimal] = []
    groups: dict[str, list[Decimal]] = {}
    seen: set[tuple[str, str]] = set()
    for fact, text in cited:
        key = (fact.object_key, fact.field)
        number = parse_decimal(text)
        if key in seen or number is None:
            continue
        seen.add(key)
        if text.strip().endswith("%") or fact.field.endswith(("_pct", "_percent")):
            percent.append(number)
        elif fact.field.endswith("_eur"):
            groups.setdefault("EUR", []).append(number)
        elif fact.field == "quantity":
            groups.setdefault("quantity", []).append(number)
    return tuple(percent), tuple(tuple(nums) for nums in groups.values() if len(nums) > 1)
