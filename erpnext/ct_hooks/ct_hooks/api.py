"""Read-only lookup of a stored Communication by its ct_action_id (PHASE_5_PLAN A7).

The Control Tower service user cannot list Email Communications through the REST list: frappe's
permission query hides them without a User Email account. So the service looks a sent email up
here instead. The lookup reads the database directly, validates the action id with one strict
pattern, and returns only the name and the modified stamp of the stored Communication, or nothing.
It writes nothing, so the write guard (guard.py) does not apply to it.
"""

from __future__ import annotations

import re
from typing import Final

import frappe

# The action ids the service issues (act.ct.<hex>), with room for a longer tail. Nothing else.
ACTION_ID_PATTERN: Final = re.compile(r"act\.ct\.[A-Za-z0-9._@-]{1,190}")
INVALID_ACTION_ID: Final = "invalid action id"


@frappe.whitelist(methods=["POST"])
def find_communication(action_id: str) -> dict[str, str] | None:
    if not isinstance(action_id, str) or ACTION_ID_PATTERN.fullmatch(action_id) is None:
        # A fixed message: the value is never echoed back.
        frappe.throw(INVALID_ACTION_ID, frappe.ValidationError)
    row = frappe.db.get_value(
        "Communication", {"ct_action_id": action_id}, ["name", "modified"], as_dict=True
    )
    if not row:
        return None
    return {"name": str(row["name"]), "modified": str(row["modified"])}
