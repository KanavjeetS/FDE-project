"""Hand-written ErpPort and context builders for the catalogue tests (no tests here)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpDoc, ErpRefused

PERSON = "ben.buyer"
ACTION = "7f3c9a1e-5b2d-4c1a-9e7f-0a1b2c3d4e5f"
SCENARIO_TS = "2026-12-19T09:00:00Z"
MODIFIED = "2026-12-01 10:00:00.000000"


def doc(doctype: str, name: str, *, modified: str = MODIFIED, **data: Any) -> ErpDoc:
    return ErpDoc(doctype=doctype, name=name, modified=modified, data=dict(data))


def ctx(
    action_type: ActionType,
    target: str,
    *,
    params: Mapping[str, Any] | None = None,
    reason: str | None = None,
    scenario_ts: str | None = SCENARIO_TS,
) -> ActionContext:
    return ActionContext(
        action_id=ACTION,
        action_type=action_type,
        target=target,
        on_behalf_of=PERSON,
        params=params or {},
        reason=reason,
        scenario_ts=scenario_ts,
    )


@dataclass
class FakeErp:
    """Records every write and serves reads from `docs`. Missing docs raise a 404 ErpRefused."""

    docs: dict[tuple[str, str], ErpDoc] = field(default_factory=dict)
    by_action: dict[tuple[str, str], ErpDoc] = field(default_factory=dict)
    call_responses: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    reads: list[tuple[str, str]] = field(default_factory=list)
    failures: dict[str, Exception] = field(
        default_factory=dict
    )  # raised after the call is recorded
    todos: set[tuple[str, str, str]] = field(
        default_factory=set
    )  # open ToDos (doctype, name, user)

    def get_doc(self, doctype: str, name: str) -> ErpDoc:
        self.reads.append((doctype, name))
        found = self.docs.get((doctype, name))
        if found is None:
            raise ErpRefused("http_404", 404)
        return found

    def find_by_action_id(self, doctype: str, action_id: str) -> ErpDoc | None:
        return self.by_action.get((doctype, action_id))

    def find_open_todo(
        self, reference_doctype: str, reference_name: str, allocated_to: str
    ) -> bool:
        return (reference_doctype, reference_name, allocated_to) in self.todos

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
        self.calls.append(
            {
                "kind": "run_doc_method",
                "doctype": doctype,
                "name": name,
                "method": method,
                "args": dict(args),
                "on_behalf_of": on_behalf_of,
                "action_id": action_id,
            }
        )
        return {"message": "ok"}

    def call_method(
        self,
        dotted: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]:
        self.calls.append(
            {
                "kind": "call_method",
                "dotted": dotted,
                "args": dict(args),
                "on_behalf_of": on_behalf_of,
                "action_id": action_id,
            }
        )
        if dotted in self.failures:
            raise self.failures[dotted]
        return self.call_responses.get(dotted, {"message": None})

    def create_doc(
        self,
        doctype: str,
        values: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> ErpDoc:
        self.calls.append(
            {
                "kind": "create_doc",
                "doctype": doctype,
                "values": dict(values),
                "on_behalf_of": on_behalf_of,
                "action_id": action_id,
            }
        )
        return doc(doctype, "PUR-ORD-NEW")

    def delete_doc(self, doctype: str, name: str, *, on_behalf_of: str, action_id: str) -> None:
        self.calls.append(
            {
                "kind": "delete_doc",
                "doctype": doctype,
                "name": name,
                "on_behalf_of": on_behalf_of,
                "action_id": action_id,
            }
        )

    def add_comment(self, doctype: str, name: str, text: str, *, on_behalf_of: str) -> None:
        self.calls.append(
            {
                "kind": "add_comment",
                "doctype": doctype,
                "name": name,
                "text": text,
                "on_behalf_of": on_behalf_of,
            }
        )
        if "add_comment" in self.failures:
            raise self.failures["add_comment"]
