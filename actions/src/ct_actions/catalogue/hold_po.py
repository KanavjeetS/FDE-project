"""hold_po: cancel a submitted Purchase Order, or put it On Hold (DESIGN section 7).

`mode` is "cancel" (nothing received or billed yet) or "hold" (update_status On Hold). A cancel
has no undo. A hold is undone by approve_po. The mode arrives in `ctx.params`; the service checks
the authority matrix for the action before this runs.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, PreCheck

DOCTYPE = "Purchase Order"
UPDATE_STATUS: Final = "erpnext.buying.doctype.purchase_order.purchase_order.update_status"
MODES: Final = frozenset({"cancel", "hold"})


class HoldPoSpec:
    action_type: ActionType = ActionType.HOLD_PO
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        mode = ctx.params.get("mode")
        if mode not in MODES:
            return PreCheck(ok=False, reason_code="MODE_INVALID")
        po = erp.get_doc(DOCTYPE, ctx.target)
        data = po.data
        code = _reason_code(data, mode)
        return PreCheck(
            ok=code == "OK",
            reason_code=code,
            modified=po.modified,
            total_eur=_decimal(data.get("grand_total")),
            before={
                "docstatus": _int(data.get("docstatus")),
                "status": data.get("status"),
                "modified": po.modified,
            },
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        mode = _mode(ctx)
        if mode == "cancel":
            erp.run_doc_method(
                DOCTYPE,
                ctx.target,
                "cancel",
                {},
                on_behalf_of=ctx.on_behalf_of,
                action_id=ctx.action_id,
            )
        else:
            erp.call_method(
                UPDATE_STATUS,
                {"status": "On Hold", "name": ctx.target},
                on_behalf_of=ctx.on_behalf_of,
                action_id=ctx.action_id,
            )
        return {"mode": mode}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        data = erp.get_doc(DOCTYPE, ctx.target).data
        return _int(data.get("docstatus")) == 2 or data.get("status") == "On Hold"

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        if ctx.params.get("mode") != "hold":
            raise ValueError("no_undo")
        # approve_po with resume takes the PO off On Hold (update_status Submitted).
        return ActionType.APPROVE_PO, {"po": ctx.target, "resume": True}


def _mode(ctx: ActionContext) -> str:
    mode = ctx.params.get("mode")
    if mode not in MODES:
        raise ValueError("invalid mode")
    return str(mode)


def _reason_code(data: Mapping[str, Any], mode: object) -> str:
    if mode not in MODES:
        return "MODE_INVALID"
    docstatus = _int(data.get("docstatus"))
    if docstatus == 2:
        return "ALREADY_CANCELLED"
    if docstatus != 1:
        return "NOT_SUBMITTED"
    if mode == "hold" and data.get("status") == "On Hold":
        return "ALREADY_ON_HOLD"
    return "OK"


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


SPEC = HoldPoSpec()
