"""Admin reads (PHASE_6_PLAN task 6.5): the clock, the last logic runs, the rule versions of those
runs, and the audit list with the chain status. AP_MANAGER only (require_manager).

The chain status walks every audit row, so it is cached on the app for CHAIN_TTL_S seconds; the
audit list itself is a keyset page, newest first.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request

from ct_webapi.audit_chain import load_chain, verify_rows
from ct_webapi.auth import SessionUser
from ct_webapi.deps import get_conn, require_manager
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso

router = APIRouter(prefix="/api/admin", tags=["admin"])

CHAIN_TTL_S: Final = 30.0
CLOCK_SQL: Final = """
SELECT as_of, mode, step_seconds, updated_run_id, updated_at
FROM ops.clock WHERE id = 'main'
"""
RUNS_SQL: Final = """
SELECT run_id, as_of, engine, rules, status, counts, started_at, finished_at, data_fingerprint
FROM ops.logic_run ORDER BY started_at DESC LIMIT 20
"""
FIRST_PAGE_SQL: Final = """
SELECT a.id, a.created_at, a.action_key, a.org_id, a.hash_prev, a.hash, p.payload
FROM ont.audit_record a LEFT JOIN ops.audit_payload p ON p.audit_id = a.id
ORDER BY a.created_at DESC, a.id DESC LIMIT %(limit)s
"""
NEXT_PAGE_SQL: Final = """
SELECT a.id, a.created_at, a.action_key, a.org_id, a.hash_prev, a.hash, p.payload
FROM ont.audit_record a LEFT JOIN ops.audit_payload p ON p.audit_id = a.id
WHERE (a.created_at, a.id) < (%(t)s, %(i)s)
ORDER BY a.created_at DESC, a.id DESC LIMIT %(limit)s
"""


@router.get("/clock")
def clock_page(
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(require_manager)],
) -> dict[str, Any]:
    row = conn.execute(CLOCK_SQL).fetchone()
    clock = None
    if row is not None:
        as_of, mode, step, run_id, updated = row
        clock = {
            "as_of": iso(as_of),
            "mode": str(mode),
            "step_seconds": None if step is None else int(step),
            "updated_run_id": run_id,
            "updated_at": iso(updated),
        }
    runs = [
        {
            "run_id": str(run_id),
            "as_of": iso(as_of),
            "engine": engine,
            "status": status,
            "counts": dict(counts or {}),
            "started_at": iso(started),
            "finished_at": iso(finished),
            "data_fingerprint": fingerprint,
        }
        for run_id, as_of, engine, _rules, status, counts, started, finished, fingerprint in (
            conn.execute(RUNS_SQL).fetchall()
        )
    ]
    return {"clock": clock, "runs": runs}


@router.get("/rules")
def rules_page(
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(require_manager)],
) -> dict[str, Any]:
    latest: dict[str, tuple[str, str]] = {}  # rule -> (version, last run that used it)
    for run_id, _as_of, _engine, rules, _status, _counts, _started, _finished, _fp in conn.execute(
        RUNS_SQL
    ).fetchall():
        for rule_id, version in dict(rules or {}).items():
            latest.setdefault(str(rule_id), (str(version), str(run_id)))
    return {
        "rules": [
            {"rule_id": rule_id, "version": version, "last_run_id": run_id}
            for rule_id, (version, run_id) in sorted(latest.items())
        ]
    }


@router.get("/audit")
def audit_page(
    request: Request,
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(require_manager)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
) -> dict[str, Any]:
    chain = _chain_status(request, conn)
    if cursor is None:
        rows = conn.execute(FIRST_PAGE_SQL, {"limit": limit}).fetchall()
    else:
        after_t, after_i = decode_cursor(cursor)
        rows = conn.execute(NEXT_PAGE_SQL, {"t": after_t, "i": after_i, "limit": limit}).fetchall()
    records = [
        {
            "id": str(row_id),
            "created_at": iso(created),
            "action_key": action_key,
            "org_id": org_id,
            "hash_prev": hash_prev,
            "hash": hash_value,
            "payload": payload,
        }
        for row_id, created, action_key, org_id, hash_prev, hash_value, payload in rows
    ]
    next_cursor = None
    if len(rows) == limit:
        last = rows[-1]
        next_cursor = encode_cursor(last[1], str(last[0]))
    return {
        "chain_ok": chain["ok"],
        "first_bad": chain["first_bad"],
        "rows": records,
        "next_cursor": next_cursor,
    }


def encode_cursor(created: datetime, row_id: str) -> str:
    raw = json.dumps({"t": iso(created), "i": row_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).rstrip(b"=").decode("ascii")


def decode_cursor(raw: str) -> tuple[datetime, str]:
    try:
        padded = raw + "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        when = datetime.fromisoformat(str(data["t"]))
        row_id = str(data["i"])
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise ApiError(422, "INVALID_CURSOR") from exc
    if when.tzinfo is None:
        raise ApiError(422, "INVALID_CURSOR")
    return when.astimezone(UTC), row_id


def _chain_status(request: Request, conn: Any) -> dict[str, Any]:
    now = time.monotonic()
    cached = request.app.state.chain_cache
    if cached is not None and now - cached[0] < CHAIN_TTL_S:
        result: dict[str, Any] = cached[1]
        return result
    rows = load_chain(conn)
    check = verify_rows(rows)
    result = {"ok": check.ok, "first_bad": check.first_bad}
    request.app.state.chain_cache = (now, result)
    return result
