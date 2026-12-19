"""R2 paid before goods receipt (PHASE_4_PLAN section 3.3).

Subject: the purchase order item. A payment that clears before the goods are received. The query
(r2_paid_before_gr.sql) gives the first clearing, the first receipt and the item's value; visibility
at as_of is decided here (L3, L5): a receipt not yet visible counts as later than the payment.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from ct_logic.canon import cents
from ct_logic.specs._common import as_amount, as_text, as_when, opt_text
from ct_logic.types import Candidate, RunContext


class _R2:
    rule_id: Final = "R2"
    subject_type: Final = "po_item"
    sql_file: Final = "r2_paid_before_gr.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        as_of = ctx.as_of
        clear_at = as_when(row["clear_first_at"])
        gr_at = as_when(row["gr_first_at"])
        value = as_amount(row["value_eur"])
        item_id = as_text(row["item_id"])
        clear_visible = clear_at is not None and clear_at <= as_of
        gr_visible = gr_at is not None and gr_at <= as_of
        clear_before_gr = _clear_before_gr(clear_at, gr_at, clear_visible, gr_visible)
        gr_id = opt_text(row["gr_id"]) if gr_visible else None
        supplier_id = as_text(row["supplier_id"])
        return Candidate(
            rule_id="R2",
            subject_type="po_item",
            subject_key=item_id,
            item_id=item_id,
            po_id=as_text(row["po_id"]),
            supplier_id=supplier_id,
            inputs={
                "clear_visible": clear_visible,
                "flow_type": as_text(row["flow_type"]),
                "is_service": opt_text(row["item_type"]) == "Service",
                "clear_before_gr": clear_before_gr,
                "value_cents": cents(value),
            },
            features={"value_eur": value},
            feature_sources={"value_eur": ("invoice", "amount_eur")},
            evidence={"clear_ref": opt_text(row["clear_first_ref"]), "gr_id": gr_id},
            evidence_at=clear_at if clear_visible else None,
            value_at_risk_eur=value,
            recommended_action="OpenSupplierQuery",
            recommended_target=supplier_id,
        )


def _clear_before_gr(
    clear_at: datetime | None,
    gr_at: datetime | None,
    clear_visible: bool,
    gr_visible: bool,
) -> bool:
    """True when the payment clears before the receipt; a receipt not yet visible is later."""
    if not clear_visible or clear_at is None:
        return False
    if not gr_visible or gr_at is None:
        return True
    return clear_at < gr_at


SPEC = _R2()
