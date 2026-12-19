"""Hand-written doubles for the ERPNext port and the catalogue specs (PHASE_5_PLAN A5-A8).

No network and no database. `FakeErp` records every write; `FakeSpec` scripts one catalogue entry
(each scripted list is consumed in order, and an exception in a list is raised instead of returned).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpDoc, PreCheck


class FakeErp:
    """Implements ErpPort. Reads return a fixed `modified`; every write is recorded in `writes`."""

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.comments: list[str] = []

    def get_doc(self, doctype: str, name: str) -> ErpDoc:
        return ErpDoc(doctype=doctype, name=name, modified="2026-12-01 10:00:00")

    def find_by_action_id(self, doctype: str, action_id: str) -> ErpDoc | None:
        return None

    def find_open_todo(
        self, reference_doctype: str, reference_name: str, allocated_to: str
    ) -> bool:
        return False

    def run_doc_method(
        self,
        doctype: str,
        name: str,
        method: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]:
        self.writes.append(f"{doctype}.{method}")
        return {}

    def call_method(
        self, dotted: str, args: Mapping[str, Any], *, on_behalf_of: str, action_id: str
    ) -> Mapping[str, Any]:
        self.writes.append(dotted)
        return {}

    def create_doc(
        self, doctype: str, values: Mapping[str, Any], *, on_behalf_of: str, action_id: str
    ) -> ErpDoc:
        self.writes.append(f"create {doctype}")
        return ErpDoc(doctype=doctype, name="PO-0001", modified="2026-12-01 10:00:00")

    def delete_doc(self, doctype: str, name: str, *, on_behalf_of: str, action_id: str) -> None:
        self.writes.append(f"delete {doctype} {name}")

    def add_comment(self, doctype: str, name: str, text: str, *, on_behalf_of: str) -> None:
        self.comments.append(text)


def default_precheck() -> PreCheck:
    return PreCheck(
        ok=True,
        reason_code="OK",
        modified="m1",
        total_eur=Decimal("100"),
        before={"on_hold": 0, "hold_comment": ""},
    )


@dataclass
class FakeSpec:
    """Implements ActionSpec with scripted answers and a record of the calls made to it."""

    action_type: ActionType = ActionType.HOLD_INVOICE
    writes_erpnext: bool = True
    precheck_result: PreCheck = field(default_factory=default_precheck)
    precheck_error: Exception | None = None
    executions: list[object] = field(default_factory=list)
    lookups: list[object] = field(default_factory=list)
    undo_type: ActionType = ActionType.RELEASE_INVOICE
    undo_error: Exception | None = None
    requires_confirmation: bool = False
    gap: str | None = None  # the secondary step still missing once the effect is found
    calls: list[str] = field(default_factory=list)

    def precheck(self, erp: Any, ctx: ActionContext) -> PreCheck:
        self.calls.append("precheck")
        if self.precheck_error is not None:
            raise self.precheck_error
        return self.precheck_result

    def lookup_done(self, erp: Any, ctx: ActionContext) -> bool:
        self.calls.append("lookup")
        if not self.lookups:
            return False
        item = self.lookups.pop(0)
        if isinstance(item, Exception):
            raise item
        return bool(item)

    def secondary_gap(self, erp: Any, ctx: ActionContext) -> str | None:
        return self.gap

    def execute(self, erp: Any, ctx: ActionContext) -> Mapping[str, Any]:
        self.calls.append("execute")
        item = self.executions.pop(0) if self.executions else {"after": {"on_hold": 1}}
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, Mapping)
        return item

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        self.calls.append("undo")
        if self.undo_error is not None:
            raise self.undo_error
        return self.undo_type, {"hold_comment": str(before.get("hold_comment", ""))}
