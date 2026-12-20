"""Fixed reference data of the BFF: id shapes, rule and severity names, action fields, the reference
process flows, and the ERPNext deep-link doctypes.

Every value here is copied from the repo's contract (docs/API.md, the ontology id checks in the
migrations, logic/config/activities.json and ct_conformance.nets). tests/test_webapi_reference.py
checks the copies against those sources.
"""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import quote

MAX_ID_LENGTH: Final = 200
_SUFFIX: Final = r"[A-Za-z0-9._@-]+"
PO_ID: Final = re.compile(rf"po\.[a-z0-9]+\.{_SUFFIX}")
EXCEPTION_ID: Final = re.compile(rf"exc\.[a-z0-9]+\.{_SUFFIX}")
INVOICE_ID: Final = re.compile(rf"inv\.[a-z0-9]+\.{_SUFFIX}")
SUPPLIER_ID: Final = re.compile(rf"sup\.[a-z0-9]+\.{_SUFFIX}")
ACTIONS_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")

RULE_IDS: Final = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1")
SEVERITY_RANK: Final = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
SEVERITY_NAME: Final = {rank: name for name, rank in SEVERITY_RANK.items()}

# action type -> (target_type of the webhook, ERPNext doctype of the target or None)
ACTION_TARGET: Final = {
    "HoldInvoice": ("Invoice", "Purchase Invoice"),
    "ReleaseInvoice": ("Invoice", "Purchase Invoice"),
    "ApprovePurchaseOrder": ("PurchaseOrder", "Purchase Order"),
    "RaisePurchaseOrder": ("Supplier", None),
    "OpenSupplierQuery": ("Supplier", None),
}
# the params each action takes (docs/API.md); the BFF sends every one, None when not given
ACTION_PARAMS: Final = {
    "HoldInvoice": ("reason", "exception_id"),
    "ReleaseInvoice": ("override_reason", "exceptions_resolved", "second_approver_id"),
    "RaisePurchaseOrder": (
        "material_key",
        "quantity",
        "unit_price_eur",
        "approver_id",
        "requisition_key",
    ),
    "ApprovePurchaseOrder": ("comment",),
    "OpenSupplierQuery": ("subject", "body", "draft_approved_by"),
}
# the one param per action that names a person whose authority the service checks. The browser
# may not supply it at all (422 INVALID_REQUEST, review finding 1): the BFF sends None for it.
IDENTITY_PARAMS: Final = {
    "ReleaseInvoice": "second_approver_id",
    "RaisePurchaseOrder": "approver_id",
    "OpenSupplierQuery": "draft_approved_by",
}

# the reference process of each flow, in activity names (ct_conformance.nets SEQUENCES, with the
# role names of logic/config/activities.json replaced by their BPI activity)
REFERENCE_SEQUENCES: Final = {
    "THREE_WAY_INV_AFTER_GR": (
        "Create Purchase Order Item",
        "Record Goods Receipt",
        "Record Invoice Receipt",
        "Clear Invoice",
    ),
    "THREE_WAY_INV_BEFORE_GR": (
        "Create Purchase Order Item",
        "Record Invoice Receipt",
        "Record Goods Receipt",
        "Clear Invoice",
    ),
    "TWO_WAY": ("Create Purchase Order Item", "Record Invoice Receipt", "Clear Invoice"),
    "CONSIGNMENT": ("Create Purchase Order Item", "Record Goods Receipt"),
}
GR_EXPECTED: Final = frozenset({"THREE_WAY_INV_AFTER_GR", "THREE_WAY_INV_BEFORE_GR", "CONSIGNMENT"})
INVOICE_EXPECTED: Final = frozenset(
    {"THREE_WAY_INV_AFTER_GR", "THREE_WAY_INV_BEFORE_GR", "TWO_WAY"}
)


def erp_url(base: str, doctype: str, name: str) -> str | None:
    """ERP_PUBLIC_URL/app/<doctype-slug>/<name>, or None when the base URL is not set."""
    if not base:
        return None
    slug = doctype.strip().lower().replace(" ", "-")
    return f"{base}/app/{slug}/{quote(name, safe='')}"
