"""R4 purchase order after the invoice (PHASE_4_PLAN section 3.5).

Subject: the purchase order item. A vendor invoice (the first evidence event) that is timestamped
before the PO was created. An evidence event whose timestamp is not OK is not trusted here; it is
routed to DQ1 (L4, L5). Days are whole days, rounded down.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Final

from ct_logic.specs._common import as_amount, as_text, as_when, opt_text
from ct_logic.types import Candidate, RunContext


class _R4:
    rule_id: Final = "R4"
    subject_type: Final = "po_item"
    sql_file: Final = "r4_po_after_invoice.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        c_at = as_when(row["c_at"])
        ev_at = as_when(row["r4_ev_at"])
        if c_at is None or ev_at is None:
            raise ValueError(
                "R4 rows carry the PO time and the evidence time (r4_po_after_invoice.sql)"
            )
        c_visible = c_at <= ctx.as_of
        before = ev_at < c_at
        days_before = max(0, (c_at - ev_at) // timedelta(days=1))
        item_id = as_text(row["item_id"])
        supplier_id = as_text(row["supplier_id"])
        net_value = as_amount(row["net_value_eur"])
        return Candidate(
            rule_id="R4",
            subject_type="po_item",
            subject_key=item_id,
            item_id=item_id,
            po_id=as_text(row["po_id"]),
            supplier_id=supplier_id,
            inputs={
                "c_visible": c_visible,
                "evidence_before_c": before,
                "evidence_ts_ok": opt_text(row["r4_ev_tsq"]) == "OK",
                "days_before": days_before,
            },
            features={"net_value_eur": net_value},
            feature_sources={"net_value_eur": ("po_item", "net_value_eur")},
            evidence={
                "evidence_ref": opt_text(row["r4_ev_ref"]),
                "c_event": opt_text(row["c_event"]),
            },
            evidence_at=c_at,
            value_at_risk_eur=net_value,
            recommended_action="OpenSupplierQuery",
            recommended_target=supplier_id,
        )


SPEC = _R4()
