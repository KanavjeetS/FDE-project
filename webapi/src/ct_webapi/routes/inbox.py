"""Inbox routes (PHASE_6_PLAN W7): the grouped inbox per PO, and the exceptions of one group.

The page reads the materialized view ops.inbox_po with keyset paging on (group_priority DESC,
po_id) and index ops.inbox_po_rank_idx. Never OFFSET. The 50 rows are chosen first; the supplier,
the risk band and the owners are joined for those rows only.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query

from ct_webapi.auth import SessionUser
from ct_webapi.deps import current_user, get_conn
from ct_webapi.errors import ApiError
from ct_webapi.fmt import as_list, iso, money, number_text
from ct_webapi.reference import PO_ID, SEVERITY_NAME, SEVERITY_RANK

router = APIRouter(prefix="/api", tags=["inbox"])

CLOCK_SQL = "SELECT as_of FROM ops.clock WHERE id = 'main'"
COUNT_SQL = "SELECT count(*) FROM ops.inbox_po g {where}"
PAGE_SQL = """
WITH page AS (
    SELECT g.po_id, g.n_open, g.max_severity_rank, g.value_at_risk_eur, g.group_priority,
           g.rules, g.oldest_evidence_at
    FROM ops.inbox_po g
    {where}
    ORDER BY g.group_priority DESC, g.po_id ASC
    LIMIT %(limit)s
)
SELECT p.po_id, p.n_open, p.max_severity_rank, p.value_at_risk_eur, p.group_priority,
       p.rules, p.oldest_evidence_at, po.supplier_id, s.name, r.band, owners.names
FROM page p
LEFT JOIN ont.purchase_order po ON po.id = p.po_id
LEFT JOIN ont.supplier s ON s.id = po.supplier_id
LEFT JOIN feat.supplier_risk r
       ON r.supplier_id = po.supplier_id
      AND r.as_of = (SELECT max(as_of) FROM feat.supplier_risk)
LEFT JOIN LATERAL (
    SELECT array_agg(DISTINCT t.owner ORDER BY t.owner) AS names
    FROM ops.exception_detail d
    JOIN ops.exception_triage t ON t.exception_id = d.exception_id
    WHERE d.po_id = p.po_id AND t.owner IS NOT NULL
) owners ON true
ORDER BY p.group_priority DESC, p.po_id ASC
"""
GROUP_SQL = """
SELECT e.id, e.rule_id, e.severity, e.status, e.value_at_risk_eur, d.subject_type,
       e.subject_key, e.invoice_id, t.owner, d.priority, d.recommended_action,
       t.snoozed_until, t.dismiss_label
FROM ops.exception_detail d
JOIN ont.exception e ON e.id = d.exception_id
LEFT JOIN ops.exception_triage t ON t.exception_id = e.id
WHERE d.po_id = %(po)s AND e.status <> 'RESOLVED'
ORDER BY d.priority DESC, e.id
LIMIT 500
"""
MAX_CURSOR_CHARS: int = 400
RULE_PATTERN = r"^(R[1-8]|DQ1)$"
SEVERITY_PATTERN = r"^(HIGH|MEDIUM|LOW)$"


def encode_cursor(priority: Decimal, po_id: str) -> str:
    """The opaque cursor of the page after (priority, po_id): URL-safe base64 of a small JSON."""
    raw = json.dumps({"p": str(priority), "o": po_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(raw: str) -> tuple[Decimal, str]:
    """(priority, po_id) of a cursor, or ApiError 422 INVALID_CURSOR. Never raises anything else."""
    invalid = ApiError(422, "INVALID_CURSOR")
    if not raw or len(raw) > MAX_CURSOR_CHARS or not raw.isascii():
        raise invalid
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise invalid from exc
    if not isinstance(data, dict):
        raise invalid
    priority, po_id = data.get("p"), data.get("o")
    if not isinstance(priority, str) or not isinstance(po_id, str):
        raise invalid
    if len(po_id) > 200 or PO_ID.fullmatch(po_id) is None:
        raise invalid
    try:
        value = Decimal(priority)
    except InvalidOperation as exc:
        raise invalid from exc
    if not value.is_finite():
        raise invalid
    return value, po_id


def reference_time(as_of: datetime | None) -> datetime:
    """The clock, or now when the clock is later than now (a clock set to the end of the data)."""
    now = datetime.now(UTC)
    if as_of is None or as_of.astimezone(UTC) > now:
        return now
    return as_of.astimezone(UTC)


def _where(rule: str | None, severity: str | None) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if rule is not None:
        clauses.append("%(rule)s = ANY (g.rules)")
        params["rule"] = rule
    if severity is not None:
        clauses.append("g.max_severity_rank = %(sev)s")
        params["sev"] = SEVERITY_RANK[severity]
    return ("WHERE " + " AND ".join(clauses)) if clauses else "", params


def _group(row: tuple[Any, ...], ref: datetime) -> dict[str, Any]:
    (po_id, n_open, rank, value, _priority, rules, oldest, supplier_id, name, band, owners) = row
    supplier = (
        None
        if supplier_id is None
        else {
            "id": str(supplier_id),
            "name": name,
            "risk_band": band,
        }
    )
    age = None if oldest is None else max(0, (ref - oldest.astimezone(UTC)).days)
    return {
        "po_id": str(po_id),
        "supplier": supplier,
        "n_open": int(n_open),
        "max_severity": SEVERITY_NAME[int(rank)],
        "value_at_risk_eur": money(value) or "0.00",
        "rules": [str(rule) for rule in as_list(rules)],
        "oldest_evidence_at": iso(oldest),
        "age_days": age,
        "owners": [str(owner) for owner in as_list(owners)],
    }


@router.get("/inbox")
def inbox_page(
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    rule: Annotated[str | None, Query(pattern=RULE_PATTERN)] = None,
    severity: Annotated[str | None, Query(pattern=SEVERITY_PATTERN)] = None,
) -> dict[str, Any]:
    where, params = _where(rule, severity)
    if cursor is not None:
        priority, po_id = decode_cursor(cursor)
        keyset = (
            "(g.group_priority < %(prio)s OR (g.group_priority = %(prio)s AND g.po_id > %(po)s))"
        )
        where = f"{where} AND {keyset}" if where else f"WHERE {keyset}"
        params.update({"prio": priority, "po": po_id})
    params["limit"] = limit
    as_of = conn.execute(CLOCK_SQL).fetchone()
    clock_as_of = None if as_of is None else as_of[0]
    count_where, count_params = _where(rule, severity)
    total = conn.execute(COUNT_SQL.format(where=count_where), count_params).fetchone()
    rows = conn.execute(PAGE_SQL.format(where=where), params).fetchall()
    ref = reference_time(clock_as_of)
    groups = [_group(row, ref) for row in rows]
    next_cursor = None
    if len(rows) == limit and rows:
        last = rows[-1]
        next_cursor = encode_cursor(Decimal(str(last[4])), str(last[0]))
    return {
        "as_of": iso(clock_as_of),
        "total_groups": int(total[0]) if total is not None else 0,
        "groups": groups,
        "next_cursor": next_cursor,
    }


@router.get("/inbox/{po_id}/exceptions")
def group_exceptions(
    po_id: Annotated[str, Path(pattern=r"^po\.[a-z0-9]+\.[A-Za-z0-9._@-]+$", max_length=200)],
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(current_user)],
) -> list[dict[str, Any]]:
    rows = conn.execute(GROUP_SQL, {"po": po_id}).fetchall()
    return [_exception_row(row) for row in rows]


def _exception_row(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        exc_id,
        rule_id,
        severity,
        status,
        value,
        subject_type,
        subject_key,
        invoice_id,
        owner,
        priority,
        recommended,
        snoozed,
        label,
    ) = row
    return {
        "id": str(exc_id),
        "rule_id": str(rule_id),
        "severity": str(severity),
        "status": str(status),
        "value_at_risk_eur": money(value),
        "subject_type": str(subject_type),
        "subject_key": str(subject_key),
        "invoice_id": invoice_id,
        "owner": owner,
        "priority": number_text(priority, 4),
        "recommended_action": recommended,
        "snoozed_until": iso(snoozed),
        "dismiss_label": label,
    }
