"""The purchase order page (PHASE_6_PLAN section 4, GET /api/purchase-orders/{id}). Read only.

Three parts: the three-way match grid per item (receipts and invoices summed; cancelled invoices
left out), the process path (the events of the order against its reference flow, with the D1 to
D7 deviations of the latest conformance run), and the ERPNext deep links of the order and its
documents.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Path

from ct_webapi.auth import SessionUser
from ct_webapi.config import Settings
from ct_webapi.deps import current_user, get_conn, get_settings
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso, money
from ct_webapi.reference import PO_ID, REFERENCE_SEQUENCES, erp_url

router = APIRouter(prefix="/api", tags=["purchase-orders"])

TOLERANCE: Final = Decimal("0.01")
PO_PATTERN: Final = f"^{PO_ID.pattern}$"

PO_SQL = """
SELECT id, document_no, company, status, grand_total_eur, order_date, supplier_id, erp_name
FROM ont.purchase_order WHERE id = %(id)s
"""
ITEMS_SQL = """
SELECT pi.id, pi.material_id, m.item_type, pi.spend_area, pi.flow_type,
       pi.net_value_eur, pi.quantity, pi.unit_price_eur, pi.promised_date
FROM ont.po_item pi LEFT JOIN ont.material m ON m.id = pi.material_id
WHERE pi.purchase_order_id = %(id)s
ORDER BY pi.id LIMIT 500
"""
GR_SQL = """
SELECT id, po_item_id, quantity, value_eur FROM ont.goods_receipt
WHERE po_item_id = ANY(%(items)s) ORDER BY id LIMIT 2000
"""
INV_SQL = """
SELECT id, po_item_id, amount_eur, status, is_return FROM ont.invoice
WHERE po_item_id = ANY(%(items)s) ORDER BY id LIMIT 2000
"""
EVENTS_SQL = """
SELECT eo.object_key, pe.activity, pe.occurred_at
FROM ont.event_object eo JOIN ont.process_event pe ON pe.id = eo.event_id
WHERE eo.object_key = ANY(%(keys)s)
ORDER BY pe.occurred_at, pe.id LIMIT 2000
"""
DEVIATIONS_SQL = """
SELECT item_id, check_id, evidence FROM feat.conformance_violation
WHERE item_id = ANY(%(items)s)
  AND as_of = (SELECT max(as_of) FROM feat.conformance_violation)
ORDER BY item_id, check_id LIMIT 500
"""
ERP_SQL = """
SELECT object_key, external_type, external_name FROM ont.external_id
WHERE system = 'erpnext' AND object_key = ANY(%(keys)s)
ORDER BY object_key LIMIT 200
"""


@router.get("/purchase-orders/{id}")
def purchase_order_page(
    po_id: Annotated[str, Path(alias="id", pattern=PO_PATTERN, max_length=200)],
    conn: Annotated[Any, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
    user: Annotated[SessionUser, Depends(current_user)],
) -> dict[str, Any]:
    row = conn.execute(PO_SQL, {"id": po_id}).fetchone()
    if row is None:
        raise ApiError(404, "PO_NOT_FOUND")
    (pid, doc, company, status, total, order_date, supplier_id, erp_name) = row
    items = conn.execute(ITEMS_SQL, {"id": po_id}).fetchall()
    item_ids = [str(item[0]) for item in items]
    grs = conn.execute(GR_SQL, {"items": item_ids}).fetchall()
    invs = conn.execute(INV_SQL, {"items": item_ids}).fetchall()
    keys = [str(pid), *item_ids, *(str(gr[0]) for gr in grs)]
    events = conn.execute(EVENTS_SQL, {"keys": keys}).fetchall()
    deviations = conn.execute(DEVIATIONS_SQL, {"items": item_ids}).fetchall()
    erp_rows = conn.execute(ERP_SQL, {"keys": [*keys, *(str(inv[0]) for inv in invs)]}).fetchall()

    flow = str(items[0][4]) if items else None
    reference = list(REFERENCE_SEQUENCES.get(flow, ())) if flow else []
    return {
        "po": {
            "id": str(pid),
            "document_no": str(doc),
            "company": str(company),
            "status": str(status),
            "grand_total_eur": money(total),
            "order_date": _day(order_date),
            "supplier_id": str(supplier_id),
            "erp_name": erp_name,
        },
        "items": [
            {
                "id": str(item_id),
                "material_id": material,
                "item_type": item_type,
                "spend_area": spend_area,
                "flow_type": str(item_flow),
                "net_value_eur": money(net),
                "quantity": _qty(quantity),
                "unit_price_eur": money(unit),
                "promised_date": _day(promised),
            }
            for (
                item_id,
                material,
                item_type,
                spend_area,
                item_flow,
                net,
                quantity,
                unit,
                promised,
            ) in items
        ],
        "match": _match_grid(items, grs, invs),
        "process": {
            "flow_type": flow,
            "events": [
                {
                    "at": iso(at),
                    "activity": str(activity),
                    "item_id": str(key) if str(key) in item_ids else None,
                    "in_reference": str(activity) in reference,
                }
                for key, activity, at in events
            ],
            "reference": reference,
            "deviations": [
                {"item_id": str(item_id), "check_id": str(check), "evidence": evidence}
                for item_id, check, evidence in deviations
            ],
        },
        "erp_links": [
            {
                "type": str(doctype),
                "name": str(name),
                "url": erp_url(settings.erp_public_url, str(doctype), str(name)),
            }
            for _key, doctype, name in erp_rows
        ],
    }


def match_status(
    flow: str | None,
    po_value: Decimal,
    gr_count: int,
    gr_value: Decimal,
    inv_count: int,
    inv_value: Decimal,
) -> str:
    """The three-way match of one item, by its flow (the order of the steps decides which value is
    compared with which; values agree within a cent)."""
    if flow is None:
        return "NOT_ASSESSED"
    if flow == "TWO_WAY":
        if inv_count == 0:
            return "NO_INVOICE"
        return "MATCHED" if _close(inv_value, po_value) else "INVOICE_VALUE_DIFFERS"
    if flow == "CONSIGNMENT":
        if gr_count == 0:
            return "NO_GOODS_RECEIPT"
        if inv_count > 0 and not _close(inv_value, gr_value):
            return "INVOICE_VALUE_DIFFERS"
        return "MATCHED"
    if flow == "THREE_WAY_INV_BEFORE_GR":
        if inv_count == 0:
            return "NO_INVOICE"
        if gr_count == 0:
            return "NO_GOODS_RECEIPT"
        return "MATCHED" if _close(gr_value, inv_value) else "GR_VALUE_DIFFERS"
    # THREE_WAY_INV_AFTER_GR: the goods come first, then the invoice
    if gr_count == 0:
        return "NO_GOODS_RECEIPT"
    if inv_count == 0:
        return "NO_INVOICE"
    return "MATCHED" if _close(inv_value, gr_value) else "INVOICE_VALUE_DIFFERS"


def _match_grid(
    items: Iterable[Any], grs: Iterable[Any], invs: Iterable[Any]
) -> list[dict[str, Any]]:
    gr_by_item: dict[str, list[tuple[Any, Any]]] = {}
    for _gr_id, item_id, quantity, value in grs:
        gr_by_item.setdefault(str(item_id), []).append((quantity, value))
    inv_by_item: dict[str, list[Decimal]] = {}
    for _inv_id, item_id, amount, status, _is_return in invs:
        if str(status) == "CANCELLED":
            continue
        inv_by_item.setdefault(str(item_id), []).append(_dec(amount))

    grid: list[dict[str, Any]] = []
    for item_id, material, _type, _area, flow, net, quantity, _unit, _promised in items:
        receipts = gr_by_item.get(str(item_id), [])
        gr_qty = sum((_dec(q) for q, _v in receipts), Decimal(0))
        gr_value = sum((_dec(v) for _q, v in receipts), Decimal(0))
        invoices = inv_by_item.get(str(item_id), [])
        inv_value = sum(invoices, Decimal(0))
        grid.append(
            {
                "item_id": str(item_id),
                "material": material,
                "po_qty": _qty(quantity),
                "po_value": money(net),
                "gr_qty": _qty(gr_qty),
                "gr_value": money(gr_value),
                "inv_qty": None,
                "inv_value": money(inv_value),
                "status": match_status(
                    str(flow),
                    _dec(net),
                    len(receipts),
                    gr_value,
                    len(invoices),
                    inv_value,
                ),
            }
        )
    return grid


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= TOLERANCE


def _dec(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


def _qty(value: Any) -> int | float | None:
    if value is None:
        return None
    number = _dec(value)
    return int(number) if number == number.to_integral_value() else float(number)


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()
