"""Helpers shared by the rule specs (PHASE_4_PLAN sections 5.2 and 6.1).

The row accessors check the type a SQL column comes back as; a wrong type is a TypeError, never a
silent coercion, so a changed query cannot quietly change a decision.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from ct_logic.canon import cents, iso


def latest(*times: datetime | None) -> datetime | None:
    """The latest of the given times, ignoring missing ones; None when all are missing."""
    present = [t for t in times if t is not None]
    return max(present) if present else None


def abs_cents(value: Decimal) -> int:
    """The absolute value of an amount in euro, in integer cents (half up)."""
    return cents(abs(value))


def as_amount(value: object) -> Decimal:
    """A euro amount from a NUMERIC column (an integer is accepted and made exact)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    raise TypeError(f"expected a euro amount, got {type(value).__name__}")


def as_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise TypeError(f"expected an integer, got {type(value).__name__}")


def as_bool(value: object) -> bool:
    """A boolean column; None (an unknown flag) is False, never a guess of True."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise TypeError(f"expected a boolean, got {type(value).__name__}")


def as_quantity(value: object) -> Decimal:
    """A quantity (NUMERIC or integer) as an exact Decimal."""
    return as_amount(value)


def as_iso(ts: datetime) -> str:
    """A timestamp as the UTC ISO text used by canonical output and ordering."""
    text = iso(ts)
    if text is None:
        raise TypeError("expected a timestamp")
    return text


def as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    raise TypeError(f"expected text, got {type(value).__name__}")


def opt_text(value: object) -> str | None:
    return None if value is None else as_text(value)


def as_when(value: object) -> datetime | None:
    """A timestamp column: None when missing; a date is not accepted (the clock must be exact)."""
    if value is None or isinstance(value, datetime):
        return value
    raise TypeError(f"expected a timestamp, got {type(value).__name__}")


def as_day(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    raise TypeError(f"expected a date, got {type(value).__name__}")


def as_list(value: object) -> list[str]:
    """A SQL text array as a list of strings; a missing array is an empty list."""
    if value is None:
        return []
    if isinstance(value, list):
        return [as_text(item) for item in value]
    raise TypeError(f"expected a SQL array, got {type(value).__name__}")
