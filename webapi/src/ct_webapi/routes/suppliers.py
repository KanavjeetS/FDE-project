"""The supplier page (PHASE_6_PLAN section 4, GET /api/suppliers/{id}). Read only, role ct_web."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path

from ct_webapi.auth import SessionUser
from ct_webapi.deps import current_user, get_conn
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso, money

router = APIRouter(prefix="/api", tags=["suppliers"])

SUPPLIER_PATTERN = r"^sup\.[a-z0-9]+\.[A-Za-z0-9._@-]+$"
TEACHING = "assigned_for_teaching"
SUPPLIER_SQL = """
SELECT id, vendor_code, name, blocked_for_invoices, rating, payment_terms, legal_entity_id
FROM ont.supplier WHERE id = %(id)s
"""
TREND_SQL = """
SELECT as_of, score, band, contributions
FROM feat.supplier_risk WHERE supplier_id = %(id)s
ORDER BY as_of DESC LIMIT 12
"""
PROPERTY_SQL = """
SELECT object_type, name, provenance_class FROM ont.property
WHERE (object_type, name) IN (('supplier', 'legal_entity_id'), ('legal_entity', 'parent_id'))
"""
CARD_SQL = """
SELECT id, lei, legal_name, status, jurisdiction, reporting_exceptions, parent_id
FROM ont.legal_entity WHERE id = %(le)s
"""
# the chain of parents, root first (depth counts up from the card; the bound stops a loop)
CHAIN_SQL = """
WITH RECURSIVE chain AS (
    SELECT id, lei, legal_name, parent_id, 0 AS depth
    FROM ont.legal_entity WHERE id = %(le)s
    UNION ALL
    SELECT l.id, l.lei, l.legal_name, l.parent_id, chain.depth + 1
    FROM ont.legal_entity l JOIN chain ON l.id = chain.parent_id
    WHERE chain.depth < 50
)
SELECT id, lei, legal_name, depth FROM chain WHERE depth > 0 ORDER BY depth DESC
"""
# the tree below the card, path ordered; a visited set (path) stops a cycle
SUBTREE_SQL = """
WITH RECURSIVE subtree AS (
    SELECT id, lei, legal_name, parent_id, 0 AS depth, ARRAY[id] AS path
    FROM ont.legal_entity WHERE id = %(le)s
    UNION ALL
    SELECT l.id, l.lei, l.legal_name, l.parent_id, subtree.depth + 1, subtree.path || l.id
    FROM ont.legal_entity l JOIN subtree ON l.parent_id = subtree.id
    WHERE subtree.depth < 20 AND NOT l.id = ANY(subtree.path)
)
SELECT id, lei, legal_name, parent_id, depth, path FROM subtree
WHERE depth > 0 ORDER BY path LIMIT 200
"""
OPEN_POS_SQL = """
SELECT id, document_no, status, grand_total_eur, erp_name FROM ont.purchase_order
WHERE supplier_id = %(id)s AND status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'ON_HOLD')
ORDER BY order_date DESC NULLS LAST, id LIMIT 50
"""
OPEN_INVOICES_SQL = """
SELECT id, erp_name, status, amount_eur, outstanding_eur, posted_at, on_hold
FROM ont.invoice WHERE supplier_id = %(id)s AND status = 'SUBMITTED'
ORDER BY posted_at DESC, id LIMIT 50
"""
EXCEPTIONS_SQL = """
SELECT e.id, e.rule_id, e.severity, e.status, e.value_at_risk_eur, e.subject_key
FROM ont.exception e
WHERE e.status <> 'RESOLVED' AND (e.supplier_id = %(id)s
    OR e.purchase_order_id IN (
        SELECT po.id FROM ont.purchase_order po WHERE po.supplier_id = %(id)s
    )
    OR e.invoice_id IN (SELECT inv.id FROM ont.invoice inv WHERE inv.supplier_id = %(id)s)
)
ORDER BY e.value_at_risk_eur DESC NULLS LAST, e.id LIMIT 50
"""
EMAILS_SQL = """
SELECT id, subject, direction, status, sent_at FROM ont.email
WHERE supplier_id = %(id)s ORDER BY sent_at DESC NULLS LAST, id LIMIT 20
"""


@router.get("/suppliers/{id}")
def supplier_page(
    supplier_id: Annotated[str, Path(alias="id", pattern=SUPPLIER_PATTERN, max_length=200)],
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(current_user)],
) -> dict[str, Any]:
    row = conn.execute(SUPPLIER_SQL, {"id": supplier_id}).fetchone()
    if row is None:
        raise ApiError(404, "SUPPLIER_NOT_FOUND")
    (sid, vendor_code, name, blocked, rating, terms, legal_entity_id) = row
    trend_rows = conn.execute(TREND_SQL, {"id": supplier_id}).fetchall()
    teaching = _teaching_properties(conn)
    return {
        "supplier": {
            "id": str(sid),
            "vendor_code": str(vendor_code),
            "name": str(name),
            "blocked_for_invoices": bool(blocked),
            "rating": rating,
            "payment_terms": terms,
            "legal_entity_id": legal_entity_id,
        },
        "risk": _risk(trend_rows),
        "trend": [
            {"as_of": iso(as_of), "score": money(score), "band": str(band)}
            for as_of, score, band, _contributions in reversed(trend_rows)
        ],
        "legal_entity": _legal_entity(conn, legal_entity_id, teaching),
        "open_pos": [
            {
                "id": str(po_id),
                "document_no": str(doc),
                "status": str(status),
                "grand_total_eur": money(total),
                "erp_name": erp,
            }
            for po_id, doc, status, total, erp in conn.execute(
                OPEN_POS_SQL, {"id": supplier_id}
            ).fetchall()
        ],
        "open_invoices": [
            {
                "id": str(inv_id),
                "erp_name": erp,
                "status": str(status),
                "amount_eur": money(amount),
                "outstanding_eur": money(outstanding),
                "posted_at": iso(posted),
                "on_hold": bool(on_hold),
            }
            for inv_id, erp, status, amount, outstanding, posted, on_hold in conn.execute(
                OPEN_INVOICES_SQL, {"id": supplier_id}
            ).fetchall()
        ],
        "exceptions": [
            {
                "id": str(exc_id),
                "rule_id": str(rule),
                "severity": str(severity),
                "status": str(status),
                "value_at_risk_eur": money(value),
                "subject_key": str(subject),
            }
            for exc_id, rule, severity, status, value, subject in conn.execute(
                EXCEPTIONS_SQL, {"id": supplier_id}
            ).fetchall()
        ],
        "emails": [
            {
                "id": str(mail_id),
                "subject": subject,
                "direction": str(direction),
                "status": str(status),
                "sent_at": iso(sent),
            }
            for mail_id, subject, direction, status, sent in conn.execute(
                EMAILS_SQL, {"id": supplier_id}
            ).fetchall()
        ],
    }


def _risk(trend_rows: list[Any]) -> dict[str, Any] | None:
    if not trend_rows:
        return None
    as_of, score, band, contributions = trend_rows[0]
    return {
        "score": money(score),
        "band": str(band),
        "contributions": contributions or {},
        "as_of": iso(as_of),
    }


def _teaching_properties(conn: Any) -> dict[tuple[str, str], str]:
    rows = conn.execute(PROPERTY_SQL).fetchall()
    return {
        (str(object_type), str(name)): str(provenance) for object_type, name, provenance in rows
    }


def _legal_entity(
    conn: Any, legal_entity_id: str | None, teaching: dict[tuple[str, str], str]
) -> dict[str, Any]:
    link_teaching = teaching.get(("supplier", "legal_entity_id")) == TEACHING
    parent_teaching = teaching.get(("legal_entity", "parent_id")) == TEACHING
    if legal_entity_id is None:
        return {"card": None, "teaching_link": False, "ancestors": [], "children": []}
    card = conn.execute(CARD_SQL, {"le": legal_entity_id}).fetchone()
    ancestors = conn.execute(CHAIN_SQL, {"le": legal_entity_id}).fetchall()
    subtree = conn.execute(SUBTREE_SQL, {"le": legal_entity_id}).fetchall()
    return {
        "card": None
        if card is None
        else {
            "id": str(card[0]),
            "lei": str(card[1]),
            "legal_name": str(card[2]),
            "status": str(card[3]),
            "jurisdiction": card[4],
            "reporting_exceptions": card[5],
        },
        "teaching_link": link_teaching,
        "ancestors": [
            {"id": str(lid), "lei": str(lei), "legal_name": str(name), "depth": int(depth)}
            for lid, lei, name, depth in ancestors
        ],
        "children": [
            {
                "id": str(lid),
                "lei": str(lei),
                "legal_name": str(name),
                "parent_id": parent,
                "depth": int(depth),
                "parent_link_teaching": parent_teaching,
            }
            for lid, lei, name, parent, depth, _path in subtree
        ],
    }
