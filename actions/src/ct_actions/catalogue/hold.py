"""hold_invoice: block a submitted, outstanding purchase invoice with a comment and no release date.

DESIGN section 7 and PHASE_5_PLAN A9. The hold carries `hold_comment` only: `block_invoice` must
never receive `release_date` (it would lapse in real days). Undo is release_invoice with the saved
comment. ERPNext's `block_invoice` writes with `db_set`, so the Comment is the only trace.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, PreCheck

DOCTYPE = "Purchase Invoice"


class HoldInvoiceSpec:
    action_type: ActionType = ActionType.HOLD_INVOICE
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        invoice = erp.get_doc(DOCTYPE, ctx.target)
        data = invoice.data
        code = _reason_code(data, ctx.reason)
        return PreCheck(
            ok=code == "OK",
            reason_code=code,
            modified=invoice.modified,
            total_eur=_decimal(data.get("grand_total")),
            before={
                "on_hold": _int(data.get("on_hold")),
                "hold_comment": data.get("hold_comment"),
                "modified": invoice.modified,
            },
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        reason = ctx.reason or ""
        erp.run_doc_method(
            DOCTYPE,
            ctx.target,
            "block_invoice",
            {"hold_comment": reason},
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        try:
            erp.add_comment(
                DOCTYPE,
                ctx.target,
                _comment(ctx, f"held for {reason}"),
                on_behalf_of=ctx.on_behalf_of,
            )
        except Exception:
            # best-effort: the hold is applied and must not be sent again to add the comment
            return {
                "method": "block_invoice",
                "comment_added": False,
                "secondary_failed": "Comment",
            }
        return {"method": "block_invoice", "comment_added": True}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        data = erp.get_doc(DOCTYPE, ctx.target).data
        return _int(data.get("on_hold")) == 1 and data.get("hold_comment") == (ctx.reason or "")

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        return ActionType.RELEASE_INVOICE, {"saved_comment": before.get("hold_comment")}


def _reason_code(data: Mapping[str, Any], reason: str | None) -> str:
    if _int(data.get("docstatus")) != 1:
        return "NOT_SUBMITTED"
    if _int(data.get("is_return")) != 0:
        return "IS_RETURN"
    if _decimal(data.get("outstanding_amount")) <= 0:
        return "NOTHING_OUTSTANDING"
    if _int(data.get("on_hold")) != 0:
        return "ALREADY_HELD"
    if not (reason or "").strip():
        return "NO_REASON"
    return "OK"


def _comment(ctx: ActionContext, text: str) -> str:
    scenario = ctx.scenario_ts or "n/a"
    return (
        f"Control Tower action {ctx.action_id[:8]} by {ctx.on_behalf_of}: {text} "
        f"(scenario date {scenario})"
    )


def _int(value: object) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(str(value))
    except ValueError:
        raise ValueError("ERPNext flag is not an integer") from None


def _decimal(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("ERPNext amount is not a number") from None
    if not number.is_finite():
        raise ValueError("ERPNext amount is not a number")
    return number


SPEC = HoldInvoiceSpec()
