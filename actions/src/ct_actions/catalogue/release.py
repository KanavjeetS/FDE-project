"""release_invoice: unblock a submitted, held purchase invoice (DESIGN section 7).

Undo is hold_invoice again, with the comment the invoice carried before the release (A9: a hold
carries no release date, so there is nothing else to restore).
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, PreCheck

DOCTYPE = "Purchase Invoice"


class ReleaseInvoiceSpec:
    action_type: ActionType = ActionType.RELEASE_INVOICE
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        invoice = erp.get_doc(DOCTYPE, ctx.target)
        data = invoice.data
        if _int(data.get("docstatus")) != 1:
            code = "NOT_SUBMITTED"
        elif _int(data.get("on_hold")) != 1:
            code = "NOT_HELD"
        else:
            code = "OK"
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
        erp.run_doc_method(
            DOCTYPE,
            ctx.target,
            "unblock_invoice",
            {},
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        try:
            erp.add_comment(
                DOCTYPE,
                ctx.target,
                _comment(ctx, "released"),
                on_behalf_of=ctx.on_behalf_of,
            )
        except Exception:
            # best-effort: the release is applied and must not be sent again to add the comment
            return {
                "method": "unblock_invoice",
                "comment_added": False,
                "secondary_failed": "Comment",
            }
        return {"method": "unblock_invoice", "comment_added": True}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        data = erp.get_doc(DOCTYPE, ctx.target).data
        return _int(data.get("on_hold")) == 0

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        return ActionType.HOLD_INVOICE, {"reason": before.get("hold_comment")}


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


SPEC = ReleaseInvoiceSpec()
