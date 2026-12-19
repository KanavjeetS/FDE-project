"""supplier_query: email the supplier and open a ToDo for the chaser (DESIGN section 7).

Requires explicit confirmation (`requires_confirmation`, enforced by the service): a sent email
cannot be unsent. The email is sent by `email.make` once, guarded by the outbox (A7). The
Communication's `ct_action_id` is stamped by the ct_hooks guard (`before_insert`) in the same
insert, from the request headers the ErpClient sends, so a lost response still leaves a findable
Communication. The ToDo is assigned to the person the action runs for. Undo closes that assignment
(close_query).
"""

import re
from collections.abc import Mapping
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from ct_actions.authority import ActionType
from ct_actions.erp import erp_user_of
from ct_actions.ports import ActionContext, ErpPort, ErpRefused, PreCheck

SUPPLIER_DOCTYPE = "Supplier"
COMMUNICATION_DOCTYPE = "Communication"
REFERENCE_DOCTYPES: Final = frozenset({"Purchase Order", "Purchase Invoice"})
MAKE_EMAIL: Final = "frappe.core.doctype.communication.email.make"
ASSIGN_TODO: Final = "frappe.desk.form.assign_to.add"
# One address, no whitespace: a value with a line break would inject mail headers.
_EMAIL: Final = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class SupplierQuerySpec:
    action_type: ActionType = ActionType.SUPPLIER_QUERY
    writes_erpnext: bool = True
    requires_confirmation: bool = True

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        params = ctx.params
        approver = _text(params.get("draft_approved_by"))
        email = _text(params.get("supplier_email"))
        subject = _text(params.get("subject"))
        body = _text(params.get("body"))
        ref_doctype = params.get("reference_doctype")
        ref_name = _text(params.get("reference_name"))
        send = params.get("send_email", 1)

        if approver is None:
            return _refuse("NO_APPROVER")
        if email is None:
            return _refuse("NO_EMAIL")
        if _EMAIL.fullmatch(email) is None:
            return _refuse("BAD_EMAIL")
        if subject is None or body is None:
            return _refuse("NO_CONTENT")
        if ref_doctype not in REFERENCE_DOCTYPES or ref_name is None:
            return _refuse("BAD_REFERENCE")
        if send not in (0, 1):
            return _refuse("PARAMS_INVALID")
        try:
            erp.get_doc(SUPPLIER_DOCTYPE, ctx.target)
        except ErpRefused as exc:
            if exc.status == 404:
                return _refuse("SUPPLIER_NOT_FOUND")
            raise
        try:
            reference = erp.get_doc(str(ref_doctype), ref_name)
        except ErpRefused as exc:
            if exc.status == 404:
                return _refuse("REFERENCE_NOT_FOUND")
            raise
        return PreCheck(
            ok=True,
            reason_code="OK",
            modified=reference.modified,
            total_eur=_decimal(reference.data.get("grand_total")),
            before={
                "supplier": ctx.target,
                "reference_doctype": ref_doctype,
                "reference_name": ref_name,
                "draft_approved_by": approver,
            },
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        params = ctx.params
        ref_doctype = str(params["reference_doctype"])
        ref_name = str(params["reference_name"]).strip()
        subject = str(params["subject"]).strip()
        made = erp.call_method(
            MAKE_EMAIL,
            {
                "doctype": ref_doctype,
                "name": ref_name,
                "recipients": [str(params["supplier_email"]).strip()],
                "subject": subject,
                "content": str(params["body"]).strip(),
                "communication_medium": "Email",
                "sent_or_received": "Sent",
                "send_email": int(params.get("send_email", 1)),
            },
            on_behalf_of=ctx.on_behalf_of,
            action_id=ctx.action_id,
        )
        communication = _returned_name(made)
        # The ToDo is a secondary step: its failure is recorded, and the email is never re-sent.
        try:
            _assign_todo(erp, ctx, ref_doctype, ref_name, subject)
        except Exception:
            return {"communication": communication, "assigned": False, "secondary_failed": "ToDo"}
        return {"communication": communication, "assigned": True}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        """True when the email (the effect) is stored. A missing ToDo is repaired here, with the
        assignment alone, so a lookup never hides a query nobody was asked to chase."""
        if erp.find_by_action_id(COMMUNICATION_DOCTYPE, ctx.action_id) is None:
            return False
        ref_doctype, ref_name, subject = _reference_of(ctx)
        if not erp.find_open_todo(ref_doctype, ref_name, erp_user_of(ctx.on_behalf_of)):
            with suppress(Exception):  # still missing: secondary_gap names it on the audit row
                _assign_todo(erp, ctx, ref_doctype, ref_name, subject)
        return True

    def secondary_gap(self, erp: ErpPort, ctx: ActionContext) -> str | None:
        ref_doctype, ref_name, _subject = _reference_of(ctx)
        if erp.find_open_todo(ref_doctype, ref_name, erp_user_of(ctx.on_behalf_of)):
            return None
        return "ToDo"

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        return ActionType.CLOSE_QUERY, {
            "reference_doctype": before.get("reference_doctype"),
            "reference_name": before.get("reference_name"),
            "assign_to": ctx.on_behalf_of,
        }


def _assign_todo(
    erp: ErpPort, ctx: ActionContext, ref_doctype: str, ref_name: str, subject: str
) -> None:
    erp.call_method(
        ASSIGN_TODO,
        {
            "args": {
                "assign_to": [erp_user_of(ctx.on_behalf_of)],
                "doctype": ref_doctype,
                "name": ref_name,
                "description": subject,
            }
        },
        on_behalf_of=ctx.on_behalf_of,
        action_id=ctx.action_id,
    )


def _reference_of(ctx: ActionContext) -> tuple[str, str, str]:
    params = ctx.params
    return (
        str(params.get("reference_doctype", "")),
        str(params.get("reference_name", "")).strip(),
        str(params.get("subject", "")).strip(),
    )


def _refuse(code: str) -> PreCheck:
    return PreCheck(ok=False, reason_code=code)


def _returned_name(response: Mapping[str, Any]) -> str | None:
    message = response.get("message")
    if isinstance(message, Mapping) and isinstance(message.get("name"), str):
        return str(message["name"])
    return None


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


SPEC = SupplierQuerySpec()
