"""R3 duplicate invoice (PHASE_4_PLAN section 3.4).

Subject: the later invoice of a pair (the query gives the pairs, with the earlier one as partner).
The number and amount tests are decided in the query (L7); the entity basis is gated by the run's
resolve_entities setting (L8). Ranking among partners: the earliest partner first.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ct_logic.specs._common import as_amount, as_bool, as_iso, as_text, as_when
from ct_logic.types import Candidate, RunContext


class _R3:
    rule_id: Final = "R3"
    subject_type: Final = "invoice"
    sql_file: Final = "r3_dup_pairs.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {
            "as_of": ctx.as_of,
            "amount_rel": ctx.dup_amount_rel,
            "window_days": ctx.dup_window_days,
            "trigram_min": ctx.dup_trigram_min,
        }

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        basis = as_text(row["basis"])
        b_id = as_text(row["b_id"])
        a_id = as_text(row["a_id"])
        a_posted = as_when(row["a_posted_at"])
        b_posted = as_when(row["b_posted_at"])
        if a_posted is None or b_posted is None:
            raise ValueError("R3 pairs carry both posting times (r3_dup_pairs.sql)")
        return Candidate(
            rule_id="R3",
            subject_type="invoice",
            subject_key=b_id,
            item_id=as_text(row["b_item_id"]),
            po_id=as_text(row["b_po_id"]),
            supplier_id=as_text(row["b_supplier_id"]),
            inputs={
                "basis": basis,
                "resolve_entities": ctx.resolve_entities,
                "number_exact": as_bool(row["number_exact"]),
                "amount_exact": as_bool(row["amount_exact"]),
            },
            features={"trigram": row["trigram"]},
            feature_sources={"trigram": ("invoice", "supplier_invoice_no")},
            evidence={"partner_id": a_id, "basis": basis},
            evidence_at=b_posted,
            value_at_risk_eur=as_amount(row["b_amount_eur"]),
            recommended_action="HoldInvoice",
            recommended_target=b_id,
            rank=(as_iso(a_posted), a_id),
        )


SPEC = _R3()
