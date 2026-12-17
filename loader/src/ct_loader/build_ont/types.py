"""Static facts of the BPI ontology build (Phase 3, task 3.8; spec section 7).

The column lists come from migration 0006 (through bridge.provenance), so the builder cannot drift
from the schema: a column added there is written by the builder only once it is in SELECT_SQL.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final

from ct_dataplane.bridge.provenance import MIGRATION, parse_catalog, parse_tables, pascal_case

TABLE_ORDER: Final[tuple[str, ...]] = (
    "organization",
    "supplier",
    "employee",
    "material",
    "purchase_order",
    "po_item",
    "purchase_requisition",
    "goods_receipt",
    "invoice",
    "payment",
    "process_event",
    "event_object",
)
NULL_LABEL: Final[str] = "<NULL>"


class UnknownFlowTypeError(ValueError):
    """An item category with no flow type. The build stops and lists every such value."""


def _columns() -> dict[str, tuple[str, ...]]:
    declared = parse_tables(MIGRATION.read_text(encoding="utf-8"))
    return {table: tuple(column.name for column in declared[table]) for table in TABLE_ORDER}


def _link_columns() -> dict[str, tuple[str, ...]]:
    links: dict[str, list[str]] = {table: [] for table in TABLE_ORDER}
    for row in parse_catalog(MIGRATION.read_text(encoding="utf-8")):
        if row.datatype.startswith("link:") and row.object_type in links:
            links[row.object_type].append(row.name)
    return {table: tuple(names) for table, names in links.items()}


COLUMNS: Final[Mapping[str, tuple[str, ...]]] = _columns()
LINK_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = _link_columns()
# Table -> ODL type name, for every table that has an _ont_hash (event_object has none).
TYPE_NAME: Final[Mapping[str, str]] = {
    table: pascal_case(table) for table in TABLE_ORDER if table != "event_object"
}
# Section 7.1: columns set by a later step (3.9 synth, 3.15 plant, 3.19 projection) and carried.
CARRY_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "supplier": ("contact_email", "risk_score", "legal_entity_id", "rating", "payment_terms"),
    "employee": ("approval_limit_eur",),
    "purchase_order": ("approved_by_id", "erp_name"),
    "po_item": ("quantity", "unit_price_eur", "promised_date"),
    "purchase_requisition": ("total_amount_eur", "priority", "department"),
    "goods_receipt": ("quantity", "erp_name", "condition"),
    "invoice": ("supplier_invoice_no", "due_date", "erp_name", "on_hold", "hold_comment"),
    "payment": ("payment_method",),
}
FLOW_TYPE: Final[Mapping[str, str]] = {
    "3-way match, invoice after GR": "THREE_WAY_INV_AFTER_GR",
    "3-way match, invoice before GR": "THREE_WAY_INV_BEFORE_GR",
    "2-way match": "TWO_WAY",
    "Consignment": "CONSIGNMENT",
}


def flow_type(item_category: str | None) -> str:
    """The po_item flow type of one BPI item category. Any other value is an error."""
    if item_category is None or item_category not in FLOW_TYPE:
        label = NULL_LABEL if item_category is None else item_category
        raise UnknownFlowTypeError(f"no flow type for item category {label!r}")
    return FLOW_TYPE[item_category]


def unknown_flow_types(values: Iterable[str | None]) -> tuple[str, ...]:
    """The distinct values without a flow type, sorted; a NULL is listed as <NULL>."""
    unknown: set[str] = set()
    for value in values:
        if value is None:
            unknown.add(NULL_LABEL)
        elif value not in FLOW_TYPE:
            unknown.add(value)
    return tuple(sorted(unknown))
