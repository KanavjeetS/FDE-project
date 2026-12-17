"""R7 order without an approved requisition (PHASE_4_PLAN section 3.8, L23).

Subject: the purchase order item. BPI: the item's requisition (feat.item_facts). Simulated log: the
requisitions linked to the purchase order, judged against the item's create time (c_at). Per §4.1
an existing BPI requisition counts as approved unless it was rejected or created after the order.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from ct_logic.specs._common import as_amount, as_int, as_list, as_text, as_when, latest, opt_text
from ct_logic.types import Candidate, RunContext


class _R7:
    rule_id: Final = "R7"
    subject_type: Final = "po_item"
    sql_file: Final = "r7_requisition.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        c_at = as_when(row["c_at"])
        if c_at is None:
            raise ValueError("R7 rows carry the PO create time (r7_requisition.sql)")
        c_visible = c_at <= ctx.as_of
        item_id = as_text(row["item_id"])
        supplier_id = as_text(row["supplier_id"])
        value = as_amount(row["net_value_eur"])
        if as_text(row["src_system"]) == "sim":
            state, evidence, pr_time = _sim_state(row)
        else:
            state, evidence, pr_time = _bpi_state(row, c_at, ctx.as_of)
        evidence_at = latest(c_at, pr_time) if state == "AFTER_PO" else c_at
        return Candidate(
            rule_id="R7",
            subject_type="po_item",
            subject_key=item_id,
            item_id=item_id,
            po_id=as_text(row["po_id"]),
            supplier_id=supplier_id,
            inputs={"c_visible": c_visible, "pr_state": state},
            features={"pr_state": state},
            feature_sources={"pr_state": ("purchase_requisition", "status")},
            evidence=evidence,
            evidence_at=evidence_at,
            value_at_risk_eur=value,
            recommended_action=None,
            recommended_target=None,
        )


def _bpi_state(
    row: Mapping[str, object], c_at: datetime, as_of: datetime
) -> tuple[str, dict[str, object], datetime | None]:
    pr_id = opt_text(row["pr_id"])
    pr_created = as_when(row["pr_created_at"])
    evidence: dict[str, object] = {"pr_id": pr_id}
    if pr_created is None or pr_created > as_of:
        return "NONE", evidence, None
    if opt_text(row["pr_status"]) == "REJECTED":
        return "REJECTED", evidence, None
    if pr_created > c_at:
        return "AFTER_PO", evidence, pr_created
    return "OK", evidence, None


def _sim_state(row: Mapping[str, object]) -> tuple[str, dict[str, object], datetime | None]:
    visible = as_int(row["sim_visible"])
    approved_at_c = as_int(row["sim_approved_at_c"])
    rejected = as_int(row["sim_rejected"])
    after_c = as_int(row["sim_after_c"])
    evidence: dict[str, object] = {"pr_ids": as_list(row["sim_pr_ids"])}
    first_created = as_when(row["sim_first_created_at"])
    if visible == 0:
        return "NONE", evidence, None
    if approved_at_c > 0:
        return "OK", evidence, None
    if rejected == visible:
        return "REJECTED", evidence, None
    if after_c == visible:
        return "AFTER_PO", evidence, first_created
    return "NOT_APPROVED", evidence, None


SPEC = _R7()
