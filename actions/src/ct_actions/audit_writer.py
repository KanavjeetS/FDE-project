"""The audit writer (PHASE_5_PLAN A2, A3): one record and payload per call, one chain, one writer.

The pure part (`make_record`, `verify_rows`, `plain`, `strip_secrets`, `audit_body`) does the maths
and the JSON shaping, and is tested without Postgres. The database part (`append`, `verify_chain`)
takes a transaction-scoped advisory lock on a fixed key, reads the last hash, and writes
`ont.audit_record` and `ops.audit_payload` in the same transaction, so the chain cannot fork.

Every record carries `_ont_hash` (sha256 of its fields) and `hash` (chain_hash over prev hash
and every field, payload included). `created_at` is strictly increasing, so the chain order is the
order of `(created_at, id)`.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import psycopg
from psycopg.types.json import Jsonb

from ct_actions.audit import ChainCheck, canonical_json, chain_hash, verify

Connection = psycopg.Connection[tuple[object, ...]]

AUDIT_LOCK_KEY: Final = 5_515_001  # fixed key of pg_advisory_xact_lock: the single audit writer
LOAD_ID: Final = "ct-actions"
_SECRET_MARKERS: Final = (
    "secret",
    "password",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "credential",
)
_HASH_EXCLUDED: Final = frozenset({"hash", "_ont_hash"})


def plain(obj: object) -> Any:
    """JSON-ready copy of an audit value. Money and floats become text, times become UTC `Z`.

    Refuses what it cannot write, so a bad value fails the action instead of landing in the chain.
    """
    if obj is None or isinstance(obj, bool | int | str):
        return obj
    if isinstance(obj, Decimal):
        return f"{obj:f}"
    if isinstance(obj, float):
        return str(obj)
    if isinstance(obj, datetime):  # before date: a datetime is a date
        if obj.utcoffset() is None:
            raise ValueError("naive datetime in audit payload")
        return obj.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for key, value in obj.items():
            if not isinstance(key, str):
                raise TypeError("audit payload keys must be strings")
            out[key] = plain(value)
        return out
    if isinstance(obj, list | tuple):
        return [plain(value) for value in obj]
    raise TypeError(f"not storable in an audit payload: {type(obj).__name__}")


def strip_secrets(obj: object) -> Any:
    """A copy with every key that names a credential removed, at any depth (plan A12)."""
    if isinstance(obj, Mapping):
        return {
            str(key): strip_secrets(value) for key, value in obj.items() if not _secret_key(key)
        }
    if isinstance(obj, list | tuple):
        return [strip_secrets(value) for value in obj]
    return obj


def _secret_key(key: object) -> bool:
    text = str(key).lower()
    return text == "auth" or any(marker in text for marker in _SECRET_MARKERS)


def audit_body(
    *,
    kind: str,
    action_type: str,
    step: str,
    target: str,
    on_behalf_of: str,
    params: Mapping[str, Any],
    reason: str | None,
    scenario_ts: str | None,
    response_code: int | None,
    correlation_id: str,
    ai_assisted: bool,
    exception_id: str | None,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    decision: str | None = None,
) -> dict[str, Any]:
    """The audit payload of one action step: the request without secrets, ERPNext before and after,
    the response code, correlation id, scenario date, AI-assisted flag and exception.
    """
    return {
        "kind": kind,
        "action_type": action_type,
        "step": step,
        "request": strip_secrets(
            {
                "target": target,
                "on_behalf_of": on_behalf_of,
                "params": dict(params),
                "reason": reason,
                "scenario_ts": scenario_ts,
            }
        ),
        "erpnext": plain({"before": dict(before), "after": dict(after)}),
        "response_code": response_code,
        "correlation_id": correlation_id,
        "ai_assisted": ai_assisted,
        "exception_id": exception_id,
        "decision": decision,
    }


def ont_hash_of(fields: Mapping[str, object]) -> str:
    """sha256 hex of the canonical JSON of a record's fields (everything except the two hashes)."""
    return hashlib.sha256(canonical_json(dict(fields)).encode("utf-8")).hexdigest()


def make_record(
    *,
    prev_hash: str | None,
    audit_id: str,
    action_id: str,
    org_id: str,
    created_at: datetime,
    load_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """One chained record as it is stored: its fields, `_ont_hash`, `hash_prev` and `hash`."""
    fields: dict[str, Any] = {
        "id": audit_id,
        "_src_system": "ct",
        "_src_record_id": audit_id,
        "_load_id": load_id,
        "_loaded_at": created_at,
        "org_id": org_id,
        "hash_prev": prev_hash,
        "created_at": created_at,
        "action_key": action_id,
        "payload": dict(payload),
    }
    row: dict[str, Any] = {**fields, "_ont_hash": ont_hash_of(fields)}
    row["hash"] = chain_hash(prev_hash, row)
    return row


def verify_rows(rows: Sequence[Mapping[str, object]]) -> ChainCheck:
    """Check the links and hashes of `rows` in chain order, and each record's content hash."""
    base = verify(rows)
    if not base.ok:
        return base
    for index, row in enumerate(rows):
        fields = {key: value for key, value in row.items() if key not in _HASH_EXCLUDED}
        try:
            expected = ont_hash_of(fields)
        except (TypeError, ValueError):
            return ChainCheck(ok=False, first_bad=index)
        if row.get("_ont_hash") != expected:
            return ChainCheck(ok=False, first_bad=index)
    return ChainCheck(ok=True, first_bad=None)


def append(
    conn: Connection,
    action_id: str,
    payload: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> str:
    """Write one audit record and its payload for `action_id`. Returns the new audit id.

    Runs in its own transaction (a savepoint inside the caller's). The advisory lock is held until
    that transaction ends, so two writers cannot read the same last hash. The caller's commit (or
    the outermost transaction block) makes the record permanent. Raises LookupError for an unknown
    action, and never includes the payload in the message.
    """
    stamp = now if now is not None else datetime.now(UTC)
    if stamp.utcoffset() is None:
        raise ValueError("naive clock reading for the audit record")
    body = plain(payload)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK_KEY,))
        org = conn.execute("SELECT org_id FROM ont.action WHERE id = %s", (action_id,)).fetchone()
        if org is None:
            raise LookupError(f"no action {action_id} to attach an audit record to")
        last = conn.execute(
            "SELECT hash, created_at FROM ont.audit_record"
            " ORDER BY created_at DESC, id DESC LIMIT 1"
        ).fetchone()
        created = stamp
        prev_hash: str | None = None
        if last is not None:
            prev_hash = str(last[0])
            floor = _as_aware(last[1]) + timedelta(microseconds=1)
            created = max(created, floor)
        audit_id = f"aud.ct.{uuid.uuid4().hex}"
        record = make_record(
            prev_hash=prev_hash,
            audit_id=audit_id,
            action_id=action_id,
            org_id=str(org[0]),
            created_at=created,
            load_id=LOAD_ID,
            payload=body,
        )
        conn.execute(
            "INSERT INTO ont.audit_record (id, _src_system, _src_record_id, _load_id, _loaded_at,"
            " _ont_hash, org_id, hash_prev, hash, created_at, action_key)"
            " VALUES (%s, 'ct', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                audit_id,
                audit_id,
                LOAD_ID,
                created,
                record["_ont_hash"],
                record["org_id"],
                prev_hash,
                record["hash"],
                created,
                action_id,
            ),
        )
        conn.execute(
            "INSERT INTO ops.audit_payload (audit_id, payload) VALUES (%s, %s)",
            (audit_id, Jsonb(body)),
        )
    return audit_id


def verify_chain(conn: Connection) -> ChainCheck:
    """Recompute the whole chain from the stored rows. Read-only."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT a.id, a._src_system, a._src_record_id, a._load_id, a._loaded_at, a._ont_hash,"
            " a.org_id, a.hash_prev, a.hash, a.created_at, a.action_key, p.payload"
            " FROM ont.audit_record a LEFT JOIN ops.audit_payload p ON p.audit_id = a.id"
            " ORDER BY a.created_at, a.id"
        ).fetchall()
    records: list[dict[str, Any]] = [
        {
            "id": row[0],
            "_src_system": row[1],
            "_src_record_id": row[2],
            "_load_id": row[3],
            "_loaded_at": row[4],
            "_ont_hash": row[5],
            "org_id": row[6],
            "hash_prev": row[7],
            "hash": row[8],
            "created_at": row[9],
            "action_key": row[10],
            "payload": row[11],
        }
        for row in rows
    ]
    return verify_rows(records)


def _as_aware(value: object) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("audit record time is not an aware timestamp")
    return value
