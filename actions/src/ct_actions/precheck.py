"""The pre-check of one action, with no write (PHASE_6_PLAN W5; task 6.1).

`check` takes the steps `service.request` takes before it writes, in the same order: the authority
table, the catalogue's pre-check with a fresh ERPNext read, the effective requester of an approval,
the explicit confirmation a spec may require, and the lock. It answers what the webhook would,
and it writes nothing: no action row, no outbox row, no ledger row, no audit row. The only statement
on the connection is the read of the authority table (`service.load_persons`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

import psycopg

from ct_actions import service
from ct_actions.authority import ActionType
from ct_actions.ports import ActionContext, ErpPort

Connection = psycopg.Connection[tuple[object, ...]]
PASSED: Final = "Pre-check passed"
NO_CATALOGUE_ENTRY: Final = "NO_CATALOGUE_ENTRY"


@dataclass(frozen=True)
class PrecheckResult:
    ok: bool
    reason_code: str  # the verdict's code: "allowed" on a pass, else the refusal code
    message: str  # fixed text; never a value from the request or from ERPNext


def check(
    conn: Connection,
    erp: ErpPort,
    registry: service.Registry,
    action_type: ActionType,
    *,
    requester: str,
    approver: str | None,
    target: str,
    params: Mapping[str, Any],
    reason: str | None,
    action_id: str,
    confirmed: bool = False,
) -> PrecheckResult:
    """The verdict the webhook would give for this request, without any write."""
    spec = registry.get(action_type)
    if spec is None:
        return _result(False, NO_CATALOGUE_ENTRY)
    values = service.draft_params(action_type, params, approver)
    actor = service.actor_for(action_type, requester, approver)
    ctx = ActionContext(
        action_id=action_id,
        action_type=action_type,
        target=target,
        on_behalf_of=actor,
        params=values,
        reason=reason,
        scenario_ts=None,
    )
    persons = service.load_persons(conn)
    pre = service.read_precheck(erp, spec, ctx)
    effective = service.effective_requester(action_type, requester, pre)
    second = values.get("second_approver")
    verdict = service.decide(
        pre,
        action_type,
        actor,
        approver,
        effective,
        persons,
        second if isinstance(second, str) else None,
        requires_confirmation=bool(getattr(spec, "requires_confirmation", False)),
        confirmed=confirmed,
    )
    return _result(verdict.accepted, verdict.reason)


def _result(ok: bool, reason: str) -> PrecheckResult:
    return PrecheckResult(
        ok=ok,
        reason_code=reason,
        message=PASSED if ok else f"Pre-check refused: {reason}",
    )
