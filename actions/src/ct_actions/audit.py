"""Pure part of the audit writer: canonical JSON, the hash chain and its verification (A3).

The database writer (task 5.5) takes a transaction lock, reads the last hash, and stores
`chain_hash(prev, row)` next to the row. This module does the maths only, so it can be tested
without Postgres. Row layout: every field of the row, plus `hash_prev` (the previous row's
`hash`, or null for the first row) and `hash` (`chain_hash` over every other field).

Verification checks links and content; it cannot see a truncated tail (a prefix of a valid
chain is valid). The hourly anchor (A10) records the head hash and count to catch that.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

HASH_FIELD: Final = "hash"
PREV_FIELD: Final = "hash_prev"
_CENT: Final = Decimal("0.01")


def canonical_json(obj: object) -> str:
    """Equal data gives equal bytes: sorted keys, compact separators, UTF-8 text kept.

    Decimal becomes a two-place money string (half-up). A datetime must be aware and is written
    in UTC with a Z suffix, to the second. Floats and unknown types are refused.
    """
    return json.dumps(_plain(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _plain(obj: object) -> object:
    if obj is None or isinstance(obj, str | int):  # bool is an int
        return obj
    if isinstance(obj, Decimal):
        return f"{obj.quantize(_CENT, rounding=ROUND_HALF_UP):f}"
    if isinstance(obj, datetime):  # before date: a datetime is a date
        if obj.utcoffset() is None:
            raise ValueError("naive datetime in audit row")
        return obj.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, list | tuple):
        return [_plain(value) for value in obj]
    if isinstance(obj, Mapping):
        if not all(isinstance(key, str) for key in obj):
            raise TypeError("audit row keys must be strings")
        return {key: _plain(value) for key, value in obj.items()}
    raise TypeError(f"not canonical: {type(obj).__name__}")


def chain_hash(hash_prev: str | None, row: Mapping[str, object]) -> str:
    """sha256 hex of (previous hash, or empty) followed by the canonical JSON of the row."""
    text = (hash_prev or "") + canonical_json(row)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ChainCheck:
    ok: bool
    first_bad: int | None  # index of the first row that does not verify


def verify(rows: Sequence[Mapping[str, object]]) -> ChainCheck:
    """Recompute the chain over `rows` in order. Input is read, never changed."""
    prev: str | None = None
    for index, row in enumerate(rows):
        if not _link_holds(row, prev):
            return ChainCheck(ok=False, first_bad=index)
        prev = str(row[HASH_FIELD])
    return ChainCheck(ok=True, first_bad=None)


def _link_holds(row: Mapping[str, object], prev: str | None) -> bool:
    if HASH_FIELD not in row or PREV_FIELD not in row:
        return False
    if (row[PREV_FIELD] or None) != (prev or None):
        return False
    body = {key: value for key, value in row.items() if key != HASH_FIELD}
    try:
        expected = chain_hash(prev, body)
    except (TypeError, ValueError):
        return False
    return row[HASH_FIELD] == expected
