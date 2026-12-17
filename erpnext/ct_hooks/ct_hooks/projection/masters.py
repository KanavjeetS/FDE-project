"""Projection masters: users, suppliers and items from the input file (task 3.18, spec section 7.4).

Run inside the backend container:
    bench --site <site> execute ct_hooks.projection.masters.run --kwargs '{"input_path": "..."}'

Users are only the owners that appear in the input; they are created disabled, without roles and
without a welcome mail. Suppliers and items are found by `ct_source_key`. An existing record is
unchanged unless its name or details differ, in which case only that field is updated.
"""

from __future__ import annotations

from typing import Any

import frappe

from ct_hooks.projection.bootstrap import COMPANY, ITEM_GROUP, SUPPLIER_GROUP
from ct_hooks.projection.input import Item, Supplier, User, read

Counts = dict[str, int]


def _new() -> Counts:
    return {"created": 0, "updated": 0, "unchanged": 0}


def _tally(counts: Counts, outcome: str) -> None:
    counts[outcome] += 1


def _user(record: User) -> str:
    if frappe.db.exists("User", record.email):
        return "unchanged"
    frappe.get_doc(
        {
            "doctype": "User",
            "email": record.email,
            "first_name": record.full_name,
            "user_type": "System User",
            "enabled": 0,
            "send_welcome_email": 0,
        }
    ).insert(ignore_permissions=True)
    return "created"


def _supplier(record: Supplier) -> str:
    existing = frappe.db.get_value(
        "Supplier", {"ct_source_key": record.key}, ["name", "supplier_details"], as_dict=True
    )
    if existing is None:
        frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": record.code,
                "supplier_group": SUPPLIER_GROUP,
                "supplier_type": "Company",
                "supplier_details": record.name,
                "ct_source_key": record.key,
            }
        ).insert(ignore_permissions=True)
        return "created"
    if existing.supplier_details == record.name:
        return "unchanged"
    frappe.db.set_value("Supplier", existing.name, "supplier_details", record.name)
    return "updated"


def _item(record: Item) -> str:
    existing = frappe.db.get_value(
        "Item", {"ct_source_key": record.key}, ["name", "item_name"], as_dict=True
    )
    if existing is None:
        frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": record.code,
                "item_name": record.name,
                "item_group": ITEM_GROUP,
                "stock_uom": "Nos",
                "is_stock_item": 1,
                "is_purchase_item": 1,
                "include_item_in_manufacturing": 0,
                "ct_source_key": record.key,
            }
        ).insert(ignore_permissions=True)
        return "created"
    if existing.item_name == record.name:
        return "unchanged"
    frappe.db.set_value("Item", existing.name, "item_name", record.name)
    return "updated"


def _owners(path: str) -> set[str]:
    owners: set[str] = set()
    for record in read(path):
        owner = getattr(record, "owner", None)
        if isinstance(owner, str):
            owners.add(owner)
    return owners


def run(input_path: str) -> dict[str, Any]:
    """Load masters from the input file; return totals and counts per kind (no values)."""
    owners = _owners(input_path)
    users = [r for r in read(input_path) if isinstance(r, User) and r.key in owners]
    suppliers = [r for r in read(input_path) if isinstance(r, Supplier)]
    items = [r for r in read(input_path) if isinstance(r, Item)]
    by_kind: dict[str, Counts] = {"users": _new(), "suppliers": _new(), "items": _new()}
    # Frappe refuses more than 60 new users a minute ("Throttled") unless an import is running,
    # as its own Data Import does. The flag is set for the user inserts only, then restored.
    was_import = frappe.flags.in_import
    frappe.flags.in_import = True
    try:
        for record in users:
            _tally(by_kind["users"], _user(record))
    finally:
        frappe.flags.in_import = was_import
    for supplier in suppliers:
        _tally(by_kind["suppliers"], _supplier(supplier))
    for item in items:
        _tally(by_kind["items"], _item(item))
    frappe.db.commit()
    total = _new()
    for counts in by_kind.values():
        for key in total:
            total[key] += counts[key]
    return {**total, "by_kind": by_kind, "company": COMPANY}
