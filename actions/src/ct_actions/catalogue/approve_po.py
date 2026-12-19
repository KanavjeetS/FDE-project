"""approve_po: approve a pending Purchase Order (DESIGN section 7).

If the site has a workflow on Purchase Order (the doc carries `workflow_state`), approval is
`frappe.model.workflow.apply_workflow` with action Approve. Otherwise it is `submit`. The path is
decided from the fresh document in execute and recorded in the summary. The authority check
(approver limit, not the requester) happens in `authority.check` before this runs; ERPNext's
Authorization Rules are hard errors, so they are not duplicated here.

`resume` (params `{"resume": True}`) is the undo of a hold (hold_po, mode "hold"): the PO must be
On Hold, and execute calls `update_status` with status "Submitted". ERPNext's update_status accepts
Draft, Submitted, On Hold and Closed, and recomputes the real submitted status (for example
"To Receive and Bill") from the quantities, so "Submitted" is the resume value (checked against the
installed source, ADR-20).
"""

import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, PreCheck

DOCTYPE = "Purchase Order"
WORKFLOW_APPLY: Final = "frappe.model.workflow.apply_workflow"
UPDATE_STATUS: Final = "erpnext.buying.doctype.purchase_order.purchase_order.update_status"
HELD_STATUS: Final = "On Hold"
RESUME_STATUS: Final = "Submitted"
# Workflow states that still await approval. Assumed names: confirm on the live site (ADR-20).
PENDING_STATES: Final = frozenset({"Draft", "Pending", "Pending Approval"})
APPROVED_STATE: Final = "Approved"


class ApprovePoSpec:
    action_type: ActionType = ActionType.APPROVE_PO
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        po = erp.get_doc(DOCTYPE, ctx.target)
        data = po.data
        code = _reason_code(data, resume=_is_resume(ctx))
        return PreCheck(
            ok=code == "OK",
            reason_code=code,
            modified=po.modified,
            total_eur=_decimal(data.get("grand_total")),
            before={
                "docstatus": _int(data.get("docstatus")),
                "owner": data.get("owner"),
                "workflow_state": data.get("workflow_state"),
                "per_received": data.get("per_received"),
                "per_billed": data.get("per_billed"),
                "modified": po.modified,
                "requester": _requester_of(data.get("ct_on_behalf_of")),
            },
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        if _is_resume(ctx):
            erp.call_method(
                UPDATE_STATUS,
                {"status": RESUME_STATUS, "name": ctx.target},
                on_behalf_of=ctx.on_behalf_of,
                action_id=ctx.action_id,
            )
            return {"path": "resume", "method": "update_status"}
        po = erp.get_doc(DOCTYPE, ctx.target)
        data = dict(po.data)
        if "workflow_state" in data:
            payload = {**data, "name": po.name}
            erp.call_method(
                WORKFLOW_APPLY,
                {"doc": json.dumps(payload, default=str), "action": "Approve"},
                on_behalf_of=ctx.on_behalf_of,
                action_id=ctx.action_id,
            )
            return {"path": "workflow", "method": WORKFLOW_APPLY}
        erp.run_doc_method(
            DOCTYPE,
            ctx.target,
            "submit",
            {},
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        return {"path": "submit", "method": "submit"}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        data = erp.get_doc(DOCTYPE, ctx.target).data
        if _is_resume(ctx):
            return data.get("status") != HELD_STATUS
        return _int(data.get("docstatus")) == 1 or data.get("workflow_state") == APPROVED_STATE

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        if _is_resume(ctx):
            # Undoing a resume puts the PO back On Hold. It must never cancel, even when nothing
            # was received or billed, because the PO was approved before it was held.
            return ActionType.HOLD_PO, {"po": ctx.target, "mode": "hold"}
        nothing_moved = (
            _decimal(before.get("per_received")) == 0 and _decimal(before.get("per_billed")) == 0
        )
        mode = "cancel" if nothing_moved else "hold"
        return ActionType.HOLD_PO, {"po": ctx.target, "mode": mode}


_ERP_USER_SUFFIX: Final = "@ct.localhost"


def _requester_of(value: object) -> str | None:
    """The user code of the person who raised the PO: its `ct_on_behalf_of` ERPNext user
    (`<code>@ct.localhost`) without the domain. None when the PO names nobody."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if name.endswith(_ERP_USER_SUFFIX):
        name = name[: -len(_ERP_USER_SUFFIX)]
    return name or None


def _is_resume(ctx: ActionContext) -> bool:
    return ctx.params.get("resume") is True


def _reason_code(data: Mapping[str, Any], *, resume: bool = False) -> str:
    docstatus = _int(data.get("docstatus"))
    if resume:
        return "OK" if docstatus == 1 and data.get("status") == HELD_STATUS else "NOT_ON_HOLD"
    if docstatus == 2:
        return "NOT_PENDING"
    if docstatus == 1:
        return "ALREADY_APPROVED"
    if "workflow_state" in data:
        state = data.get("workflow_state")
        if state == APPROVED_STATE:
            return "ALREADY_APPROVED"
        return "OK" if state in PENDING_STATES else "NOT_PENDING"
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


SPEC = ApprovePoSpec()
