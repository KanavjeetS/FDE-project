"""The contract between the service (task 5.5) and the ERPNext client plus catalogue (task 5.4).

Phase 5 plan section 2. Both sides code against these names; nothing else is shared. The service
tests use a fake `ErpPort`; the catalogue tests use the same fake or a mock HTTP transport.
Every error carries a FIXED code and the HTTP status, never a response body, a header or a
request value (plan A12).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from ct_actions.authority import ActionType


class ErpError(Exception):
    """Any failed ERPNext call. `status` is the HTTP status or None for no response."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class ErpTimeout(ErpError):
    """No answer in time: the outcome is unknown (look up before any retry, plan A7/A8)."""


class ErpTransient(ErpError):
    """429 or 5xx."""


class ErpRefused(ErpError):
    """4xx other than 429: fail fast, never retried (includes the ct_hooks guard's 403)."""


@dataclass(frozen=True)
class ErpDoc:
    doctype: str
    name: str
    modified: str
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionContext:
    """What one execution needs; built by the service from `ont.action` plus the request."""

    action_id: str
    action_type: ActionType
    target: str  # ERPNext document name (invoice or PO) or supplier name for a query or raise
    on_behalf_of: str  # the person; checked by the service and again by ct_hooks
    params: Mapping[str, Any] = field(default_factory=dict)
    reason: str | None = None
    scenario_ts: str | None = None  # replay-clock date for the Comment and the audit payload

    @property
    def short_id(self) -> str:
        """The id a person reads in an ERPNext Comment (DESIGN section 7: "action 7f3c"): the
        first 8 characters after the namespace, so act.ct.39d119ea... reads 39d119ea."""
        return self.action_id.rsplit(".", 1)[-1][:8]


@dataclass(frozen=True)
class PreCheck:
    ok: bool
    reason_code: str  # fixed code, e.g. "ALREADY_HELD", "NOT_SUBMITTED", "OK"
    modified: str | None = None  # ERPNext `modified` captured as the optimistic lock
    total_eur: Decimal | None = None  # grand total, for the authority check
    before: Mapping[str, Any] = field(default_factory=dict)  # the fields the audit stores


class ErpPort(Protocol):
    """The only way `ct_actions` touches ERPNext. Implemented by `erp.ErpClient`."""

    def get_doc(self, doctype: str, name: str) -> ErpDoc: ...

    def find_by_action_id(self, doctype: str, action_id: str) -> ErpDoc | None: ...

    def find_open_todo(
        self, reference_doctype: str, reference_name: str, allocated_to: str
    ) -> bool:
        """Whether an open ToDo of `allocated_to` is on the reference document (a read)."""
        ...

    def run_doc_method(
        self,
        doctype: str,
        name: str,
        method: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]: ...

    def call_method(
        self,
        dotted: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]: ...

    def create_doc(
        self,
        doctype: str,
        values: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> ErpDoc: ...

    def delete_doc(self, doctype: str, name: str, *, on_behalf_of: str, action_id: str) -> None: ...

    def add_comment(self, doctype: str, name: str, text: str, *, on_behalf_of: str) -> None: ...


class ActionSpec(Protocol):
    """One catalogue entry (`catalogue/<action>.py` exposes `SPEC`)."""

    action_type: ActionType
    writes_erpnext: bool

    def precheck(self, erp: ErpPort, ctx: ActionContext) -> PreCheck: ...

    def lookup_done(self, erp: ErpPort, ctx: ActionContext) -> bool:
        """True when ERPNext already shows this action's effect (idempotency, plan A7)."""
        ...

    def execute(self, erp: ErpPort, ctx: ActionContext) -> Mapping[str, Any]:
        """Perform the write and return the ERPNext response summary (no secrets)."""
        ...

    def undo(
        self, ctx: ActionContext, before: Mapping[str, Any]
    ) -> tuple[ActionType, Mapping[str, Any]]:
        """The compensating action type and params, built from the audited `before` fields."""
        ...
