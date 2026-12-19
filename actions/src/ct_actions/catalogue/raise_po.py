"""raise_po: create a draft Purchase Order for a supplier that is not blocked for invoices.

DESIGN section 7. The PO is created as a draft (never submitted here: approve_po does that after
the authority check). `ct_action_id` and `ct_on_behalf_of` are added by the client on every
create; the scenario date goes in `ct_scenario_ts` and the posting date. Undo deletes the draft
found through the source action id, because the PO name is not known at undo time.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort, ErpRefused, PreCheck

PO_DOCTYPE = "Purchase Order"
SUPPLIER_DOCTYPE = "Supplier"
# ERPNext `Supplier.hold_type`: "Invoices" and "All" block invoices; "Payments" does not.
BLOCKS_INVOICES: Final = frozenset({"All", "Invoices"})


class RaisePoSpec:
    action_type: ActionType = ActionType.RAISE_PO
    writes_erpnext: bool = True
    requires_confirmation: bool = False

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck:
        try:
            supplier = erp.get_doc(SUPPLIER_DOCTYPE, ctx.target)
        except ErpRefused as exc:
            if exc.status == 404:
                return PreCheck(ok=False, reason_code="SUPPLIER_NOT_FOUND")
            raise
        data = supplier.data
        on_hold = _int(data.get("on_hold"))
        hold_type = data.get("hold_type")
        before: dict[str, Any] = {
            "supplier": ctx.target,
            "on_hold": on_hold,
            "hold_type": hold_type,
        }

        total: Decimal | None = None
        if on_hold == 1 and hold_type in BLOCKS_INVOICES:
            code = "SUPPLIER_BLOCKED"
        elif not _text(ctx.params.get("company")) or not _text(ctx.params.get("currency")):
            code = "PARAMS_MISSING"
        else:
            problem = _item_problem(ctx.params.get("items"))
            if problem is not None:
                code = problem
            else:
                code = "OK"
                total = _total(ctx.params["items"])
        return PreCheck(
            ok=code == "OK",
            reason_code=code,
            modified=supplier.modified,
            total_eur=total,
            before=before,
        )

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        values: dict[str, Any] = {
            "supplier": ctx.target,
            "company": ctx.params["company"],
            "currency": ctx.params["currency"],
            "items": [dict(item) for item in ctx.params["items"]],
        }
        if ctx.scenario_ts:
            values["ct_scenario_ts"] = ctx.scenario_ts
            values["transaction_date"] = ctx.scenario_ts[:10]
        doc = erp.create_doc(
            PO_DOCTYPE, values, on_behalf_of=ctx.on_behalf_of, action_id=ctx.action_id
        )
        return {"po": doc.name, "state": "draft"}

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        return erp.find_by_action_id(PO_DOCTYPE, ctx.action_id) is not None

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        return ActionType.DELETE_DRAFT_PO, {"source_action_id": ctx.action_id}


def _item_problem(raw: object) -> str | None:
    if raw is None or (isinstance(raw, list | tuple) and not raw):
        return "NO_ITEMS"
    if not isinstance(raw, list | tuple):
        return "ITEMS_INVALID"
    for item in raw:
        if not isinstance(item, Mapping):
            return "ITEMS_INVALID"
        qty = _number(item.get("qty"))
        rate = _number(item.get("rate"))
        if not _text(item.get("item_code")) or not _text(item.get("schedule_date")):
            return "ITEMS_INVALID"
        if qty is None or rate is None or qty <= 0 or rate < 0:
            return "ITEMS_INVALID"
    return None


def _total(items: Any) -> Decimal:
    total = Decimal("0")
    for item in items:
        qty = _number(item["qty"])
        rate = _number(item["rate"])
        if qty is None or rate is None:
            raise ValueError("items were validated before totalling")
        total += qty * rate
    return total


def _number(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(value: object) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(str(value))
    except ValueError:
        raise ValueError("ERPNext flag is not an integer") from None


SPEC = RaisePoSpec()
