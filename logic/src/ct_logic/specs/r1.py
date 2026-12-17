"""R1 three-way match: invoice against goods receipt (PHASE_4_PLAN section 3.2).

Subject: the purchase order item. The row comes from logic/features/r1_match.sql, which already
holds the invoice and receipt totals, the document ids and the open invoice a hold would target.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ct_logic.specs._common import (
    abs_cents,
    as_amount,
    as_int,
    as_list,
    as_text,
    as_when,
    latest,
    opt_text,
)
from ct_logic.types import Candidate, RunContext


class _R1:
    rule_id: Final = "R1"
    subject_type: Final = "po_item"
    sql_file: Final = "r1_match.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        inv_sum = as_amount(row["inv_sum"])
        receipt = as_amount(row["receipt_eur"])
        n_inv = as_int(row["n_inv"])
        n_gr = as_int(row["n_gr"])
        gap = inv_sum - receipt
        abs_gap = abs_cents(gap)
        # The simulated log has no receipt for some invoices: those are MISSING_GOODS (L6).
        missing_goods = as_text(row["src_system"]) == "sim" and n_gr == 0
        item_id = as_text(row["item_id"])
        target = opt_text(row["target_invoice_id"])
        return Candidate(
            rule_id="R1",
            subject_type="po_item",
            subject_key=item_id,
            item_id=item_id,
            po_id=as_text(row["po_id"]),
            supplier_id=as_text(row["supplier_id"]),
            inputs={
                "flow_type": as_text(row["flow_type"]),
                "n_inv": n_inv,
                "n_gr": n_gr,
                "missing_goods_rule": missing_goods,
                "excess_cents": abs_gap - ctx.tolerance_cents,
                "abs_gap_cents": abs_gap,
            },
            features={"inv_sum": inv_sum, "receipt_eur": receipt, "n_inv": n_inv, "n_gr": n_gr},
            feature_sources={
                "inv_sum": ("invoice", "amount_eur"),
                "receipt_eur": ("goods_receipt", "value_eur"),
                "n_inv": ("invoice", "id"),
                "n_gr": ("goods_receipt", "id"),
            },
            evidence={
                "invoice_ids": as_list(row["invoice_ids"]),
                "gr_ids": as_list(row["gr_ids"]),
            },
            evidence_at=latest(as_when(row["last_inv_at"]), as_when(row["last_gr_at"])),
            value_at_risk_eur=inv_sum if missing_goods else abs(gap),
            recommended_action="HoldInvoice" if target is not None else None,
            recommended_target=target,
        )


SPEC = _R1()
