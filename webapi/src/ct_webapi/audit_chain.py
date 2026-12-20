"""Verification of the audit hash chain for the admin page (PHASE_6_PLAN task 6.5).

This is a copy of the pure hash logic of ct_actions.audit and ct_actions.audit_writer.verify_rows.
The BFF does not depend on ct-actions (its lock file is not touched);
tests/test_webapi_audit_chain.py
checks the copy against the action service's own verifier. The read is the same query as
ct_actions.audit_writer.verify_chain, run by the BFF role (read only).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

HASH_FIELD: Final = "hash"
PREV_FIELD: Final = "hash_prev"
HASH_EXCLUDED: Final = frozenset({"hash", "_ont_hash"})
_CENT: Final = Decimal("0.01")

CHAIN_SQL = """
SELECT a.id, a._src_system, a._src_record_id, a._load_id, a._loaded_at, a._ont_hash,
       a.org_id, a.hash_prev, a.hash, a.created_at, a.action_key, p.payload
FROM ont.audit_record a LEFT JOIN ops.audit_payload p ON p.audit_id = a.id
ORDER BY a.created_at, a.id
"""
CHAIN_COLUMNS: Final = (
    "id",
    "_src_system",
    "_src_record_id",
    "_load_id",
    "_loaded_at",
    "_ont_hash",
    "org_id",
    "hash_prev",
    "hash",
    "created_at",
    "action_key",
    "payload",
)


@dataclass(frozen=True)
class ChainCheck:
    ok: bool
    first_bad: int | None  # index of the first row that does not verify


def canonical_json(obj: object) -> str:
    """Equal data gives equal bytes: sorted keys, compact separators, UTF-8 text kept."""
    return json.dumps(_plain(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _plain(obj: object) -> object:
    if obj is None or isinstance(obj, str | int):
        return obj
    if isinstance(obj, Decimal):
        return f"{obj.quantize(_CENT, rounding=ROUND_HALF_UP):f}"
    if isinstance(obj, datetime):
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
    text = (hash_prev or "") + canonical_json(row)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ont_hash_of(fields: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_json(dict(fields)).encode("utf-8")).hexdigest()


def verify(rows: Sequence[Mapping[str, object]]) -> ChainCheck:
    prev: str | None = None
    for index, row in enumerate(rows):
        if not _link_holds(row, prev):
            return ChainCheck(ok=False, first_bad=index)
        prev = str(row[HASH_FIELD])
    return ChainCheck(ok=True, first_bad=None)


def verify_rows(rows: Sequence[Mapping[str, object]]) -> ChainCheck:
    """Links and hashes of `rows` in chain order, and each record's content hash."""
    base = verify(rows)
    if not base.ok:
        return base
    for index, row in enumerate(rows):
        fields = {key: value for key, value in row.items() if key not in HASH_EXCLUDED}
        try:
            expected = ont_hash_of(fields)
        except (TypeError, ValueError):
            return ChainCheck(ok=False, first_bad=index)
        if row.get("_ont_hash") != expected:
            return ChainCheck(ok=False, first_bad=index)
    return ChainCheck(ok=True, first_bad=None)


def load_chain(conn: Any) -> list[dict[str, Any]]:
    """Every audit row in chain order (read only)."""
    rows = conn.execute(CHAIN_SQL).fetchall()
    return [dict(zip(CHAIN_COLUMNS, row, strict=True)) for row in rows]


def check_chain(conn: Any) -> ChainCheck:
    """Recompute the whole chain from the stored rows (read only)."""
    return verify_rows(load_chain(conn))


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
