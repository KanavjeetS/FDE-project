"""Typed reads of ontology objects, each field with its provenance class (PHASE_7_PLAN D5, D12).

An object is {"key", "object_type", "fields": {name: {"value", "provenance_class"}}}. Values are
text. The class comes from ont.property through the same read-only role. A column the catalog does
not classify is refused, never guessed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ct_assistant.tools.base import ToolContext, ToolError, require_key
from ct_assistant.tools.db import as_text, provenance_map

GOODS_RECEIPT_CAP: Final = 10
_INVOICE_SQL: Final = (
    "SELECT id, erp_name, supplier_invoice_no, amount_eur, outstanding_eur, status, is_return, "
    "on_hold, hold_comment, posted_at, due_date, po_item_id, supplier_id "
    "FROM ont.invoice WHERE id = %s"
)
_PURCHASE_ORDER_SQL: Final = (
    "SELECT id, document_no, company, doc_type, status, grand_total_eur, erp_name, supplier_id, "
    "order_date FROM ont.purchase_order WHERE id = %s"
)
_PO_ITEM_SQL: Final = (
    "SELECT id, flow_type, spend_area, net_value_eur, quantity, unit_price_eur, promised_date, "
    "purchase_order_id, material_id FROM ont.po_item WHERE id = %s"
)
_GOODS_RECEIPT_SQL: Final = (
    "SELECT id, posted_at, quantity, value_eur, erp_name, condition, po_item_id "
    "FROM ont.goods_receipt WHERE id = %s"
)
_GOODS_RECEIPTS_FOR_ITEM_SQL: Final = (
    "SELECT id, posted_at, quantity, value_eur, erp_name, condition, po_item_id "
    "FROM ont.goods_receipt WHERE po_item_id = %s ORDER BY posted_at, id LIMIT 11"
)
_SUPPLIER_SQL: Final = (
    "SELECT id, vendor_code, name, blocked_for_invoices, contact_email, risk_score, "
    "legal_entity_id, rating, payment_terms FROM ont.supplier WHERE id = %s"
)
_RISK_SQL: Final = (
    "SELECT as_of, score, band FROM feat.supplier_risk WHERE supplier_id = %s "
    "AND as_of <= (SELECT as_of FROM ops.clock WHERE id = 'main') "
    "ORDER BY as_of DESC LIMIT 1"
)
_EVENT_SQL: Final = (
    "SELECT id, activity, occurred_at, recorded_at, ts_quality, performed_by_id "
    "FROM ont.process_event WHERE id = %s"
)
# Columns that never leave the database for a model: contact details are read by the action service.
_SUPPLIER_EXCLUDED: Final = frozenset({"contact_email"})

Object = dict[str, Any]


def field_entry(value: object, provenance: str) -> dict[str, Any]:
    """One field of an answer: its text value and its provenance class."""
    return {"value": as_text(value), "provenance_class": provenance}


def make_object(
    ctx: ToolContext,
    object_type: str,
    row: Mapping[str, Any],
    *,
    exclude: frozenset[str] = frozenset(),
) -> Object:
    """Build one object from a row. Every returned column must have a catalog class."""
    catalog = provenance_map(ctx.db, object_type)
    fields: dict[str, Any] = {}
    for name, value in row.items():
        if name == "id" or name in exclude:
            continue
        provenance = catalog.get(name)
        if provenance is None:
            raise ToolError(f"no provenance recorded for {object_type}.{name}")
        fields[name] = field_entry(value, provenance)
    return {"key": str(row["id"]), "object_type": object_type, "fields": fields}


def _one(
    ctx: ToolContext,
    sql: str,
    key: str,
    object_type: str,
    exclude: frozenset[str] = frozenset(),
) -> Object | None:
    rows = ctx.db.fetch(sql, (key,))
    if not rows:
        return None
    return make_object(ctx, object_type, rows[0], exclude=exclude)


def load_invoice(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _INVOICE_SQL, key, "invoice")


def load_purchase_order(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _PURCHASE_ORDER_SQL, key, "purchase_order")


def load_po_item(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _PO_ITEM_SQL, key, "po_item")


def load_goods_receipt(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _GOODS_RECEIPT_SQL, key, "goods_receipt")


def load_supplier(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _SUPPLIER_SQL, key, "supplier", _SUPPLIER_EXCLUDED)


def load_event(ctx: ToolContext, key: str) -> Object | None:
    return _one(ctx, _EVENT_SQL, key, "process_event")


def supplier_risk(ctx: ToolContext, supplier_key: str) -> dict[str, Any] | None:
    """The latest risk row at the clock's time. Its columns come from the feature store."""
    rows = ctx.db.fetch(_RISK_SQL, (supplier_key,))
    if not rows:
        return None
    row = rows[0]
    return {
        "as_of": field_entry(row["as_of"], "derived"),
        "score": field_entry(row["score"], "derived"),
        "band": field_entry(row["band"], "derived"),
    }


def get_invoice(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["invoice_key"], "invoice_key", ("inv",))
    obj = load_invoice(ctx, key)
    if obj is None:
        raise ToolError("invoice not found")
    return {"object": obj}


def get_po(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["po_key"], "po_key", ("po",))
    obj = load_purchase_order(ctx, key)
    if obj is None:
        raise ToolError("purchase order not found")
    return {"object": obj}


def get_po_item(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["po_item_key"], "po_item_key", ("poi",))
    obj = load_po_item(ctx, key)
    if obj is None:
        raise ToolError("purchase order item not found")
    return {"object": obj}


def get_goods_receipts(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["po_item_key"], "po_item_key", ("poi",))
    rows = ctx.db.fetch(_GOODS_RECEIPTS_FOR_ITEM_SQL, (key,))
    items: list[Object] = []
    for row in rows[:GOODS_RECEIPT_CAP]:
        obj = make_object(ctx, "goods_receipt", row)
        if ctx.overlay is not None and ctx.subject_key == key:
            for name in ctx.overlay.nulls_for("goods_receipt"):
                if name in obj["fields"]:
                    obj["fields"][name] = {**obj["fields"][name], "value": None}
        items.append(obj)
    return {"items": items, "truncated": len(rows) > GOODS_RECEIPT_CAP}


def get_supplier(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["supplier_key"], "supplier_key", ("sup",))
    obj = load_supplier(ctx, key)
    if obj is None:
        raise ToolError("supplier not found")
    return {"object": obj, "risk": supplier_risk(ctx, key)}
