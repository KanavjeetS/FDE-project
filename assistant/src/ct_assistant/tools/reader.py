"""Read one object by key, for the validator's re-reads (PHASE_7_PLAN section 5, validator).

The validator checks each cited fact against the database through the same read-only role and the
same provenance catalog the tools use. It never reads the overlay.
"""

from __future__ import annotations

from typing import Final

from ct_assistant.tools.base import KEY_MAX_CHARS, ToolContext
from ct_assistant.tools.exception import load_exception
from ct_assistant.tools.objects import (
    Object,
    load_event,
    load_goods_receipt,
    load_invoice,
    load_po_item,
    load_purchase_order,
    load_supplier,
)
from ct_assistant.tools.policy import policy_object
from ct_assistant.tools.rule import rule_object

_NO_OBJECT: Final = None


def read_object(ctx: ToolContext, key: str) -> Object | None:
    """The object a key names, or None when the key is malformed, of an unknown kind, or absent."""
    if not isinstance(key, str) or not key or len(key) > KEY_MAX_CHARS:
        return _NO_OBJECT
    prefix, _, rest = key.partition(".")
    if not rest:
        return _NO_OBJECT
    readers = {
        "inv": load_invoice,
        "poi": load_po_item,
        "po": load_purchase_order,
        "sup": load_supplier,
        "gr": load_goods_receipt,
        "evt": load_event,
        "exc": load_exception,
    }
    reader = readers.get(prefix)
    if reader is not None:
        return reader(ctx, key)
    if prefix == "rule":
        return rule_object(ctx.rules_dir, rest)
    if prefix == "policy":
        return policy_object(rest)
    return _NO_OBJECT
