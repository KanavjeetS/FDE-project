"""The exception detail behind the drawer (PHASE_6_PLAN section 4, GET /api/exceptions/{id})."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path

from ct_webapi.auth import SessionUser
from ct_webapi.deps import current_user, get_conn
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso, money
from ct_webapi.reference import ACTION_TARGET

router = APIRouter(prefix="/api", tags=["exceptions"])

EXCEPTION_SQL = """
SELECT e.id, e.rule_id, e.rule_version, e.status, e.severity, e.subject_key,
       e.value_at_risk_eur, e.invoice_id, e.po_item_id, e.purchase_order_id, e.supplier_id,
       t.owner, t.snoozed_until, t.dismiss_label, t.note,
       d.reason, d.features, d.feature_classes, d.evidence, d.relies_on_synthetic,
       d.recommended_action, d.recommended_target
FROM ont.exception e
LEFT JOIN ops.exception_detail d ON d.exception_id = e.id
LEFT JOIN ops.exception_triage t ON t.exception_id = e.id
WHERE e.id = %(exc)s
"""
EVENTS_SQL = """
SELECT as_of, kind, status, severity
FROM ops.exception_event WHERE exception_id = %(exc)s
ORDER BY as_of, kind
LIMIT 200
"""
ACTIONS_SQL = """
SELECT a.id, a.action_type, a.state, a.requester_id, a._loaded_at
FROM ont.action a
WHERE a.exception_id = %(exc)s OR a.invoice_id = %(inv)s
ORDER BY a._loaded_at DESC
LIMIT 50
"""
ERP_SQL = """
SELECT external_name FROM ont.external_id
WHERE system = 'erpnext' AND object_key = %(key)s AND external_type = %(type)s
"""


@router.get("/exceptions/{id}")
def exception_detail(
    exc_id: Annotated[
        str,
        Path(alias="id", pattern=r"^exc\.[a-z0-9]+\.[A-Za-z0-9._@-]+$", max_length=200),
    ],
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(current_user)],
) -> dict[str, Any]:
    row = conn.execute(EXCEPTION_SQL, {"exc": exc_id}).fetchone()
    if row is None:
        raise ApiError(404, "EXCEPTION_NOT_FOUND")
    (
        exc_id_value,
        rule_id,
        rule_version,
        status,
        severity,
        subject_key,
        value,
        invoice_id,
        po_item_id,
        purchase_order_id,
        supplier_id,
        owner,
        snoozed,
        label,
        note,
        reason,
        features,
        classes,
        evidence,
        synthetic,
        recommended_action,
        recommended_target,
    ) = row
    events = conn.execute(EVENTS_SQL, {"exc": exc_id}).fetchall()
    actions = conn.execute(ACTIONS_SQL, {"exc": exc_id, "inv": invoice_id}).fetchall()
    timeline = _timeline(events, actions)
    return {
        "exception": {
            "id": str(exc_id_value),
            "rule_id": str(rule_id),
            "rule_version": str(rule_version),
            "status": str(status),
            "severity": str(severity),
            "subject_key": str(subject_key),
            "value_at_risk_eur": money(value),
            "invoice_id": invoice_id,
            "po_item_id": po_item_id,
            "purchase_order_id": purchase_order_id,
            "supplier_id": supplier_id,
            "owner": owner,
            "snoozed_until": iso(snoozed),
            "dismiss_label": label,
            "note": note,
        },
        "rule": {"id": str(rule_id), "version": str(rule_version), "reason": reason},
        "features": features or {},
        "feature_classes": classes or {},
        "evidence": evidence or {},
        "relies_on_synthetic": bool(synthetic),
        "timeline": timeline,
        "recommended": _recommended(conn, recommended_action, recommended_target),
        "actions": [
            {
                "id": str(action_id),
                "type": str(action_type),
                "state": str(state),
                "requester": str(requester),
                "at": iso(at),
            }
            for action_id, action_type, state, requester, at in actions
        ],
    }


def _timeline(events: list[Any], actions: list[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = [
        {
            "at": iso(at),
            "kind": str(kind),
            "label": f"{str(kind).capitalize()}: severity {severity}, status {status}",
            "source": "logic",
            "_sort": at,
        }
        for at, kind, status, severity in events
    ]
    items += [
        {
            "at": iso(at),
            "kind": "ACTION",
            "label": f"{action_type} {state}",
            "source": "action",
            "_sort": at,
        }
        for _action_id, action_type, state, _requester, at in actions
    ]
    items.sort(key=lambda item: item["_sort"])
    for item in items:
        del item["_sort"]
    return items


def _recommended(conn: Any, action: str | None, target: str | None) -> dict[str, Any]:
    if action is None or action not in ACTION_TARGET:
        return {"action": action, "target_type": None, "target_key": target, "erp_name": None}
    target_type, doctype = ACTION_TARGET[action]
    erp_name = None
    if doctype is not None and target is not None:
        found = conn.execute(ERP_SQL, {"key": target, "type": doctype}).fetchone()
        erp_name = None if found is None else str(found[0])
    return {
        "action": action,
        "target_type": target_type,
        "target_key": target,
        "erp_name": erp_name,
    }
