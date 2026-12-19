"""close_query: end a supplier query by removing the open ToDo (undo of supplier_query).

A sent email cannot be unsent; closing only ends the chase. The ToDo is identified by its
reference document and the assignee, because undo runs without the ToDo name. The removal uses
`assign_to.remove`: `assign_to.close` refuses any session user other than the assignee, and the
service user is never the assignee. Lookup treats "no open ToDo for this person on this reference"
as done. There is no undo of a close.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from ct_actions.authority import ActionType
from ct_actions.erp import erp_user_of
from ct_actions.ports import ActionContext, ErpPort, ErpRefused, PreCheck

REFERENCE_DOCTYPES: Final = frozenset({"Purchase Order", "Purchase Invoice"})
REMOVE_ASSIGNMENT: Final = "frappe.desk.form.assign_to.remove"
GET_VALUE: Final = "frappe.client.get_value"


class CloseQuerySpec:
    action_type: ActionType = ActionType.CLOSE_QUERY
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        assignee = _text(ctx.params.get("assign_to"))
        ref_doctype = ctx.params.get("reference_doctype")
        ref_name = _text(ctx.params.get("reference_name"))
        if assignee is None:
            return PreCheck(ok=False, reason_code="PARAMS_MISSING")
        if ref_doctype not in REFERENCE_DOCTYPES or ref_name is None:
            return PreCheck(ok=False, reason_code="BAD_REFERENCE")
        try:
            reference = erp.get_doc(str(ref_doctype), ref_name)
        except ErpRefused as exc:
            if exc.status == 404:
                return PreCheck(ok=False, reason_code="REFERENCE_NOT_FOUND")
            raise
        return PreCheck(
            ok=True,
            reason_code="OK",
            modified=reference.modified,
            total_eur=_decimal(reference.data.get("grand_total")),
            before={
                "reference_doctype": ref_doctype,
                "reference_name": ref_name,
                "assign_to": assignee,
                "modified": reference.modified,
            },
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        ref_doctype, ref_name, assignee = _target(ctx)
        erp.call_method(
            REMOVE_ASSIGNMENT,
            {"doctype": ref_doctype, "name": ref_name, "assign_to": erp_user_of(assignee)},
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        return {"removed": True}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        ref_doctype, ref_name, assignee = _target(ctx)
        filters = {
            "reference_type": ref_doctype,
            "reference_name": ref_name,
            "allocated_to": assignee,
            "status": "Open",
        }
        response = erp.call_method(
            GET_VALUE,
            {"doctype": "ToDo", "fieldname": "name", "filters": filters},
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        return not response.get("message")

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        raise ValueError("no_undo")


def _target(ctx: ActionContext) -> tuple[str, str, str]:
    ref_doctype = ctx.params.get("reference_doctype")
    ref_name = _text(ctx.params.get("reference_name"))
    assignee = _text(ctx.params.get("assign_to"))
    if ref_doctype not in REFERENCE_DOCTYPES or ref_name is None or assignee is None:
        raise ValueError("close_query params are invalid")
    return str(ref_doctype), ref_name, assignee


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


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


SPEC = CloseQuerySpec()
