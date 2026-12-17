"""R5 approval limit and split purchase orders (PHASE_4_PLAN section 3.6, L22).

Subject: the purchase order. The query gives the approver, the limit, the totals and, for a split
pair, the earliest partner order of the same supplier within the window (L22). Value at risk:
a missing or system approver: the total; an excess over the limit: the excess; a split pair: the
two totals less the higher of the two limits.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Final

from ct_logic.canon import cents, money
from ct_logic.specs._common import as_amount, as_bool, as_text, as_when, opt_text
from ct_logic.types import Candidate, RunContext


class _R5:
    rule_id: Final = "R5"
    subject_type: Final = "purchase_order"
    sql_file: Final = "r5_approval.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of, "split_window_days": ctx.split_window_days}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        po_id = as_text(row["po_id"])
        total = as_amount(row["grand_total_eur"])
        approver = opt_text(row["approved_by_id"])
        approver_missing = approver is None
        approver_system = as_bool(row["approver_system"])
        limit = _opt_amount(row["approval_limit_eur"])
        partner_id = opt_text(row["partner_id"])
        partner_total = _opt_amount(row["partner_total_eur"])
        partner_limit = _opt_amount(row["partner_limit_eur"])
        # The limit is judged only for a present, non-system approver with a known limit.
        judged = not approver_missing and not approver_system and limit is not None
        over = max(0, cents(total - limit)) if judged and limit is not None else 0
        features: dict[str, object] = {"grand_total_eur": total}
        if limit is not None:
            features["approval_limit_eur"] = limit
        return Candidate(
            rule_id="R5",
            subject_type="purchase_order",
            subject_key=po_id,
            item_id=None,
            po_id=po_id,
            supplier_id=as_text(row["supplier_id"]),
            inputs={
                "approver_missing": approver_missing,
                "approver_system": approver_system,
                "over_cents": over,
                "split_pair": partner_id is not None,
            },
            features=features,
            feature_sources={
                "grand_total_eur": ("purchase_order", "grand_total_eur"),
                "approval_limit_eur": ("employee", "approval_limit_eur"),
            },
            evidence={
                "approved_by_id": approver,
                "partner_id": partner_id,
                "partner_total_eur": money(partner_total),
                "partner_limit_eur": money(partner_limit),
            },
            evidence_at=as_when(row["po_c_at"]),
            value_at_risk_eur=_value(
                total, limit, partner_total, partner_limit, over, approver_missing, approver_system
            ),
            recommended_action="ApprovePurchaseOrder",
            recommended_target=po_id,
        )


def _opt_amount(value: object) -> Decimal | None:
    return None if value is None else as_amount(value)


def _value(
    total: Decimal,
    limit: Decimal | None,
    partner_total: Decimal | None,
    partner_limit: Decimal | None,
    over: int,
    approver_missing: bool,
    approver_system: bool,
) -> Decimal:
    """The value at risk in euro, in the order of the decision table (section 3.6)."""
    if approver_missing or approver_system:
        return total
    if over > 0 and limit is not None:
        return total - limit
    if partner_total is not None and partner_limit is not None and limit is not None:
        return partner_total + total - max(limit, partner_limit)
    return Decimal(0)


SPEC = _R5()
