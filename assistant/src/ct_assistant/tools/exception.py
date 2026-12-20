"""The exception tool: the exception row, its detail (reason and features), and the clock."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ct_assistant.tools.base import PROVENANCE_CLASSES, ToolContext, ToolError, require_key
from ct_assistant.tools.db import as_text
from ct_assistant.tools.objects import Object, field_entry, make_object

_EXCEPTION_SQL: Final = (
    "SELECT id, rule_id, rule_version, status, severity, subject_key, value_at_risk_eur, "
    "invoice_id, po_item_id, purchase_order_id, supplier_id FROM ont.exception WHERE id = %s"
)
_DETAIL_SQL: Final = (
    "SELECT exception_id, reason, recommended_action, recommended_target, evidence_at, features, "
    "feature_classes FROM ops.exception_detail WHERE exception_id = %s"
)
_CLOCK_SQL: Final = "SELECT as_of FROM ops.clock WHERE id = 'main'"


def load_exception(ctx: ToolContext, key: str) -> Object | None:
    rows = ctx.db.fetch(_EXCEPTION_SQL, (key,))
    if not rows:
        return None
    return make_object(ctx, "exception", rows[0])


def _features(row: Mapping[str, Any]) -> list[dict[str, str | None]]:
    """Each feature with the class its detail row records. A missing or unknown class is refused."""
    features: Mapping[str, Any] = row.get("features") or {}
    classes: Mapping[str, Any] = row.get("feature_classes") or {}
    out: list[dict[str, str | None]] = []
    for name in sorted(features):
        provenance = classes.get(name)
        if provenance is None:
            raise ToolError(f"missing feature class for {name}")
        if provenance not in PROVENANCE_CLASSES:
            raise ToolError(f"invalid feature class for {name}")
        out.append(
            {
                "name": name,
                "value": as_text(features[name]),
                "provenance_class": str(provenance),
            }
        )
    return out


def get_exception(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["exception_id"], "exception_id", ("exc",))
    obj = load_exception(ctx, key)
    if obj is None:
        raise ToolError("exception not found")
    detail_rows = ctx.db.fetch(_DETAIL_SQL, (key,))
    detail: dict[str, Any] | None = None
    if detail_rows:
        row = detail_rows[0]
        detail = {
            "reason": field_entry(row["reason"], "derived"),
            "recommended_action": field_entry(row["recommended_action"], "derived"),
            "recommended_target": field_entry(row["recommended_target"], "derived"),
            "evidence_at": field_entry(row["evidence_at"], "derived"),
            "features": _features(row),
        }
    clock_rows = ctx.db.fetch(_CLOCK_SQL, ())
    clock = field_entry(clock_rows[0]["as_of"], "derived") if clock_rows else None
    return {"object": obj, "detail": detail, "clock": clock}
