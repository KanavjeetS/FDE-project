"""Canonical text forms, so that equal data always serialises to equal bytes."""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal


def cents(value: Decimal) -> int:
    """Whole cents, half-up (away from zero). Floats are refused."""
    if not isinstance(value, Decimal):
        raise TypeError(f"cents() needs a Decimal, not {type(value).__name__}")
    return int((value * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):f}"


def iso(ts: datetime | None) -> str | None:
    """UTC with a Z suffix, to the second. A naive datetime is refused."""
    if ts is None:
        return None
    if ts.utcoffset() is None:
        raise ValueError("naive datetime")
    return ts.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


def _plain(obj: object) -> object:
    if obj is None or isinstance(obj, (str, int)):  # bool is an int
        return obj
    if isinstance(obj, Decimal):
        return money(obj)
    if isinstance(obj, datetime):  # before date: a datetime is a date
        return iso(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, (list, tuple)):
        return [_plain(value) for value in obj]
    if isinstance(obj, Mapping) and all(isinstance(key, str) for key in obj):
        return {key: _plain(value) for key, value in obj.items()}
    raise TypeError(f"not canonical: {type(obj).__name__}")


def canonical(obj: object) -> str:
    return json.dumps(_plain(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
