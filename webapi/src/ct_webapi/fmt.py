"""Output formats of the BFF: money as a two-place string, times as ISO-8601 UTC with a Z suffix."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


def money(value: Decimal | int | float | str | None) -> str | None:
    """A money value as text with two places ("1234.50"), or None when there is no value."""
    if value is None:
        return None
    return f"{Decimal(str(value)):.2f}"


def iso(value: datetime | None) -> str | None:
    """An aware timestamp in UTC, ISO-8601 with a Z suffix ("2026-12-19T05:10:00Z")."""
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("naive timestamp")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def number_text(value: Decimal | int | None, places: int) -> str | None:
    """A decimal as text with a fixed number of places, or None."""
    if value is None:
        return None
    return f"{Decimal(str(value)):.{places}f}"


def as_list(value: Any) -> list[Any]:
    """A SQL array or None as a list (None is empty)."""
    if value is None:
        return []
    return list(value)
