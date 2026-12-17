"""R8 paid after the due date (PHASE_4_PLAN section 3.9).

Subject: the invoice. Late days come from the query (cleared date against the due date); a payment
on or before the due date is ON_TIME and does not fire.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ct_logic.specs._common import as_amount, as_day, as_int, as_list, as_text, as_when, opt_text
from ct_logic.types import Candidate, RunContext


class _R8:
    rule_id: Final = "R8"
    subject_type: Final = "invoice"
    sql_file: Final = "r8_late_payment.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        due = as_day(row["due_date"])
        late = as_int(row["late_days"])
        invoice_id = as_text(row["invoice_id"])
        return Candidate(
            rule_id="R8",
            subject_type="invoice",
            subject_key=invoice_id,
            item_id=as_text(row["po_item_id"]),
            po_id=as_text(row["po_id"]),
            supplier_id=opt_text(row["supplier_id"]),
            inputs={"late_days": late},
            features={"due_date": due, "late_days": late},
            feature_sources={
                "due_date": ("invoice", "due_date"),
                "late_days": ("payment", "cleared_at"),
            },
            evidence={
                "payment_ids": as_list(row["payment_ids"]),
                "due_date": due.isoformat(),
            },
            evidence_at=as_when(row["evidence_at"]),
            value_at_risk_eur=as_amount(row["amount_eur"]),
            recommended_action=None,
            recommended_target=None,
        )


SPEC = _R8()
