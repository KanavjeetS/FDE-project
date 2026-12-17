"""Custom fields that ct_hooks adds to ERPNext v16 doctypes (task 3.18, spec section 7.2 step 7).

Every field is read-only and no-copy. `ct_source_key` is the skip-if-exists key of the projection
(unique on the header doctypes, not on Purchase Order Item); `ct_action_id` is the idempotency
key of `actions/` (unique on Purchase Order and Communication). `ensure()` creates a field that
is missing and updates one whose definition differs; everything else is left alone, so a second
run changes nothing.
"""

from __future__ import annotations

from typing import Any, Final

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

COMPARE_KEYS: Final[tuple[str, ...]] = (
    "fieldtype",
    "unique",
    "read_only",
    "no_copy",
    "length",
    "search_index",
)


def _field(
    fieldname: str,
    fieldtype: str,
    label: str,
    *,
    unique: bool = False,
    length: int = 0,
    search_index: bool = False,
) -> dict[str, Any]:
    return {
        "fieldname": fieldname,
        "fieldtype": fieldtype,
        "label": label,
        "read_only": 1,
        "no_copy": 1,
        "unique": 1 if unique else 0,
        "length": length,
        "search_index": 1 if search_index else 0,
    }


def _scenario_ts() -> dict[str, Any]:
    return _field("ct_scenario_ts", "Datetime", "CT Scenario Time")


def _source_key(*, unique: bool) -> dict[str, Any]:
    return _field(
        "ct_source_key", "Data", "CT Source Key", unique=unique, length=200, search_index=True
    )


CUSTOM_FIELDS: Final[dict[str, list[dict[str, Any]]]] = {
    "Purchase Order": [
        _scenario_ts(),
        _source_key(unique=True),
        _field("ct_action_id", "Data", "CT Action ID", unique=True, length=140),
    ],
    "Purchase Receipt": [_scenario_ts(), _source_key(unique=True)],
    "Purchase Invoice": [_scenario_ts(), _source_key(unique=True)],
    "Payment Entry": [_scenario_ts(), _source_key(unique=True)],
    "Purchase Order Item": [_source_key(unique=False)],
    "Supplier": [_source_key(unique=True)],
    "Item": [_source_key(unique=True)],
    "Communication": [_field("ct_action_id", "Data", "CT Action ID", unique=True, length=140)],
}


def _outcome(doctype: str, spec: dict[str, Any]) -> str:
    """'created', 'updated' or 'unchanged' for one field, compared with the stored Custom Field."""
    name = f"{doctype}-{spec['fieldname']}"
    stored = frappe.db.get_value("Custom Field", name, list(COMPARE_KEYS), as_dict=True)
    if stored is None:
        return "created"
    for key in COMPARE_KEYS:
        expected = spec[key]
        actual = stored.get(key)
        if isinstance(expected, int):
            same = int(actual or 0) == expected
        else:
            same = str(actual or "") == str(expected)
        if not same:
            return "updated"
    return "unchanged"


def ensure() -> dict[str, int]:
    """Create or update the custom fields that differ; return counts per outcome."""
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    pending: dict[str, list[dict[str, Any]]] = {}
    for doctype, specs in CUSTOM_FIELDS.items():
        for spec in specs:
            outcome = _outcome(doctype, spec)
            counts[outcome] += 1
            if outcome != "unchanged":
                pending.setdefault(doctype, []).append(spec)
    if pending:
        create_custom_fields(pending, update=True)
    return counts
