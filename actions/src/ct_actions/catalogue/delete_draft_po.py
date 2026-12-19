"""delete_draft_po: delete a Purchase Order that is still a draft (the undo of raise_po).

The draft is named either by `target` (the PO name) or, when `params["source_action_id"]` is set,
by the action that created it (looked up with find_by_action_id). The source id wins when both
are given, so an undo never deletes a PO that the source action did not create. Deleting a draft
has no undo of its own.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, ErpRefused, PreCheck

DOCTYPE = "Purchase Order"


class DeleteDraftPoSpec:
    action_type: ActionType = ActionType.DELETE_DRAFT_PO
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        name = _resolve(erp, ctx)
        if name is None:
            return PreCheck(ok=False, reason_code="NOT_FOUND")
        try:
            po = erp.get_doc(DOCTYPE, name)
        except ErpRefused as exc:
            if exc.status == 404:
                return PreCheck(ok=False, reason_code="NOT_FOUND")
            raise
        data = po.data
        is_draft = _int(data.get("docstatus")) == 0
        return PreCheck(
            ok=is_draft,
            reason_code="OK" if is_draft else "NOT_DRAFT",
            modified=po.modified,
            total_eur=_decimal(data.get("grand_total")),
            before={"docstatus": _int(data.get("docstatus")), "modified": po.modified},
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        name = _resolve(erp, ctx)
        if name is None:
            raise ValueError("no draft to delete")
        erp.delete_doc(DOCTYPE, name, on_behalf_of=ctx.on_behalf_of, action_id=ctx.action_id)
        return {"deleted": True}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        name = _resolve(erp, ctx)
        if name is None:
            return True
        try:
            erp.get_doc(DOCTYPE, name)
        except ErpRefused as exc:
            if exc.status == 404:
                return True
            raise
        return False

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        raise ValueError("no_undo")


def _resolve(erp: ErpPort, ctx: ActionContext) -> str | None:
    source = ctx.params.get("source_action_id")
    if isinstance(source, str) and source:
        draft = erp.find_by_action_id(DOCTYPE, source)
        return None if draft is None else draft.name
    return ctx.target or None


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


SPEC = DeleteDraftPoSpec()
