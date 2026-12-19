"""The action service (PHASE_5_PLAN A2, A4-A7, section 3): request, authority, pre-check, undo.

Every action is an `ont.action` row. The pipeline runs in this order, and every step that writes
runs inside a transaction block of its own:

1. Insert the row as REQUESTED (committed at once, so a crash leaves a visible request).
2. Read the pre-check from ERPNext, outside any transaction (a read; it also supplies the grand
   total that the authority matrix needs, and the `modified` timestamp used as the lock).
3. In one transaction: load the authority table, decide, then either accept (state ACCEPTED plus one
   outbox row) or refuse (state REFUSED plus one audit row with the fixed reason). Nothing else is
   written on a refusal.

Only the worker calls ERPNext for a write. An undo is a new action with `of_action_id` set, built
from the catalogue's `undo` of the original, and it goes through the same pipeline.

The service never reads or writes a secret; the ERPNext client carries the keys.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final, cast

import psycopg

from ct_actions import authority
from ct_actions.audit_writer import LOAD_ID, append, audit_body, ont_hash_of, plain, strip_secrets
from ct_actions.authority import ActionType, Person
from ct_actions.outbox import enqueue
from ct_actions.ports import ActionContext, ActionSpec, ErpError, ErpPort, PreCheck
from ct_actions.states import State, can_move

Connection = psycopg.Connection[tuple[object, ...]]
Registry = Mapping[ActionType, ActionSpec]  # catalogue.REGISTRY has this shape

ERP_UNAVAILABLE: Final = "ERP_UNAVAILABLE"
NO_LOCK: Final = "NO_LOCK"
CONFIRMATION_REQUIRED: Final = "CONFIRMATION_REQUIRED"
NO_UNDO: Final = "NO_UNDO"
_TOTAL_REQUIRED: Final = frozenset({ActionType.RELEASE_INVOICE, ActionType.APPROVE_PO})
# The columns of one ont.action row, in the order their hash is taken (insert, move and verify).
ACTION_FIELDS: Final = (
    "id",
    "_src_system",
    "_src_record_id",
    "_load_id",
    "_loaded_at",
    "org_id",
    "action_type",
    "state",
    "requester_id",
    "approver_id",
    "ai_assisted",
    "of_action_id",
    "target_key",
    "reason",
    "exception_id",
)


class ActionStateError(ValueError):
    """An undo that the action state does not allow (only an EXECUTED action can be undone)."""


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reason: str  # an authority Reason value on allow, else a fixed refusal code
    pre: PreCheck | None = None


@dataclass(frozen=True)
class Outcome:
    action_id: str
    state: State
    reason: str
    audit_id: str | None = None


@dataclass(frozen=True)
class Draft:
    action_id: str
    action_type: ActionType
    requester: str
    approver: str | None
    target: str
    params: Mapping[str, Any]
    reason: str | None
    exception_id: str | None
    org_id: str
    of_action_id: str | None
    ai_assisted: bool
    scenario_ts: str | None
    confirmed: bool = False  # the caller's explicit yes, for specs that require it
    is_undo: bool = False  # a compensating action: the requester rules of approve_PO do not apply


def actor_for(action_type: ActionType, requester: str, approver: str | None) -> str:
    """The person an action runs for: the approver for release and PO approval, else requester."""
    if action_type in (ActionType.RELEASE_INVOICE, ActionType.APPROVE_PO):
        return approver or ""
    return requester


def draft_params(
    action_type: ActionType, params: Mapping[str, Any], approver: str | None
) -> dict[str, Any]:
    """The params the catalogue sees. A supplier query's draft approver is the person the authority
    checks (the approver), never a value the caller wrote into `draft_approved_by`."""
    out = dict(params)
    if action_type is ActionType.SUPPLIER_QUERY:
        out["draft_approved_by"] = approver
    return out


def effective_requester(
    action_type: ActionType, requester: str | None, pre: PreCheck | None
) -> str:
    """The requester an approval is checked against: the one given, else the person the PO records
    as its raiser (`PreCheck.before["requester"]`). Empty when neither is known, and the authority
    then refuses the approval as REQUESTER_MISSING."""
    if requester:
        return requester
    if action_type is ActionType.APPROVE_PO and pre is not None:
        found = pre.before.get("requester")
        if isinstance(found, str) and found.strip():
            return found.strip()
    return ""


def action_hash(fields: Mapping[str, object]) -> str:
    """The `_ont_hash` of an ont.action row: sha256 of its fields in plain form. Times are
    normalised by `plain`, so a value written and the same value read back hash alike."""
    return ont_hash_of(plain(dict(fields)))


def undo_reason(action_id: str, comp_params: Mapping[str, Any]) -> str:
    """The reason of a compensating action. A hold undone from a release carries the comment the
    release saved (`reason`): the hold writes it as its hold_comment (A9, G5.1). Any other undo
    keeps a note that it undoes `action_id`."""
    saved = comp_params.get("reason")
    if isinstance(saved, str) and saved.strip():
        return saved
    return f"undo of {action_id}"


def read_precheck(erp: ErpPort, spec: ActionSpec, ctx: ActionContext) -> PreCheck | None:
    """The catalogue's pre-check, or None when ERPNext cannot be read (the request is refused)."""
    try:
        return spec.precheck(erp, ctx)
    except ErpError:
        return None


def decide(
    pre: PreCheck | None,
    action_type: ActionType,
    actor: str,
    approver: str | None,
    requester: str | None,
    persons: Mapping[str, Person],
    second_approver: str | None,
    *,
    requires_confirmation: bool = False,
    confirmed: bool = False,
    is_undo: bool = False,
) -> Verdict:
    """The verdict: authority first, then the explicit confirmation a spec may require, then the
    pre-check and the lock (pure)."""
    if pre is None:
        return Verdict(accepted=False, reason=ERP_UNAVAILABLE)
    total = pre.total_eur
    if total is None:
        # No total: release and PO approval refuse (NaN is no amount); the rest need none.
        total = Decimal("NaN") if action_type in _TOTAL_REQUIRED else Decimal("0")
    decision = authority.check(
        action_type.value,
        actor,
        approver,
        requester,
        total,
        persons,
        second_approver,
        is_undo=is_undo,
    )
    if not decision.allowed:
        return Verdict(accepted=False, reason=decision.reason.value, pre=pre)
    if requires_confirmation and not confirmed:
        return Verdict(accepted=False, reason=CONFIRMATION_REQUIRED, pre=pre)
    if not pre.ok:
        return Verdict(accepted=False, reason=pre.reason_code, pre=pre)
    if pre.modified is None:
        return Verdict(accepted=False, reason=NO_LOCK, pre=pre)
    return Verdict(accepted=True, reason=decision.reason.value, pre=pre)


def evaluate(
    erp: ErpPort,
    spec: ActionSpec,
    ctx: ActionContext,
    *,
    action_type: ActionType,
    actor: str,
    approver: str | None,
    requester: str | None,
    persons: Mapping[str, Person],
    second_approver: str | None = None,
    requires_confirmation: bool = False,
    confirmed: bool = False,
    is_undo: bool = False,
) -> Verdict:
    """The pre-check read followed by `decide`, for callers that hold no transaction."""
    return decide(
        read_precheck(erp, spec, ctx),
        action_type,
        actor,
        approver,
        requester,
        persons,
        second_approver,
        requires_confirmation=requires_confirmation,
        confirmed=confirmed,
        is_undo=is_undo,
    )


def request(
    conn: Connection,
    erp: ErpPort,
    registry: Registry,
    action_type: str,
    requester: str,
    approver: str | None,
    target: str,
    params: Mapping[str, Any],
    reason: str | None,
    exception_id: str | None,
    *,
    org_id: str,
    ai_assisted: bool = False,
    scenario_ts: str | None = None,
    confirmed: bool = False,
    now: datetime | None = None,
) -> Outcome:
    """Request one action. For approve_po, `requester` raised the PO and `approver` approves it.
    For release, `approver` is the releasing AP manager and `params["second_approver"]` the second
    one over the threshold. A spec that requires confirmation (supplier_query) is refused unless
    `confirmed` is True."""
    draft = Draft(
        action_id=_new_action_id(),
        action_type=ActionType(action_type),
        requester=requester,
        approver=approver,
        target=target,
        params=dict(params),
        reason=reason,
        exception_id=exception_id,
        org_id=org_id,
        of_action_id=None,
        ai_assisted=ai_assisted,
        scenario_ts=scenario_ts,
        confirmed=confirmed,
    )
    return _submit(conn, erp, registry, draft, now if now is not None else _utc_now())


def undo(
    conn: Connection,
    erp: ErpPort,
    registry: Registry,
    action_id: str,
    actor: str,
    *,
    scenario_ts: str | None = None,
    confirmed: bool = False,
    now: datetime | None = None,
) -> Outcome:
    """Request the compensating action of an EXECUTED action, as a new action with its own audit.

    When the catalogue cannot undo the action (its `undo` raises ValueError("no_undo")), the undo is
    recorded as REFUSED with the fixed code NO_UNDO, with its audit row, and nothing is written.
    """
    stamp = now if now is not None else _utc_now()
    rows = _rows(
        conn,
        "SELECT state, action_type, target_key, org_id, exception_id FROM ont.action WHERE id = %s",
        (action_id,),
    )
    if not rows:
        raise LookupError(f"no action {action_id}")
    state, original_type, target, org_id, exception_id = rows[0]
    if state != State.EXECUTED.value:
        raise ActionStateError(f"only an EXECUTED action can be undone, this one is {state}")
    earlier = _rows(
        conn,
        "SELECT 1 FROM ont.action WHERE of_action_id = %s"
        " AND state IN ('REQUESTED', 'ACCEPTED', 'EXECUTED', 'UNDONE')",
        (action_id,),
    )
    if earlier:
        raise ActionStateError("this action already has an undo in progress or done")
    writes = _rows(
        conn,
        "SELECT payload FROM ops.outbox WHERE action_id = %s AND state IN ('sent', 'done')"
        " ORDER BY id DESC LIMIT 1",
        (action_id,),
    )
    if not writes:
        raise ActionStateError("no ERPNext write is recorded for this action")
    payload = cast(Mapping[str, Any], writes[0][0])
    original = ActionType(str(original_type))
    spec = _spec(registry, original)
    context = ActionContext(
        action_id=action_id,
        action_type=original,
        target=str(target),
        on_behalf_of=str(payload["on_behalf_of"]),
        params=cast(Mapping[str, Any], payload["params"]),
        reason=cast(str | None, payload["reason"]),
        scenario_ts=cast(str | None, payload["scenario_ts"]),
    )
    undo_exception = None if exception_id is None else str(exception_id)
    try:
        compensating, comp_params = spec.undo(context, cast(Mapping[str, Any], payload["before"]))
    except ValueError as exc:
        if str(exc) != "no_undo":
            raise
        refused = Draft(
            action_id=_new_action_id(),
            action_type=original,
            requester=actor,
            approver=actor,
            target=str(target),
            params={},
            reason=f"undo of {action_id}",
            exception_id=undo_exception,
            org_id=str(org_id),
            of_action_id=action_id,
            ai_assisted=False,
            scenario_ts=scenario_ts,
        )
        return _refuse_unexecuted(conn, refused, actor, NO_UNDO, stamp)
    draft = Draft(
        action_id=_new_action_id(),
        action_type=compensating,
        requester=actor,
        approver=actor,
        target=str(target),
        params=dict(comp_params),
        reason=undo_reason(action_id, comp_params),
        exception_id=undo_exception,
        org_id=str(org_id),
        of_action_id=action_id,
        ai_assisted=False,
        scenario_ts=scenario_ts,
        confirmed=confirmed,
        is_undo=True,
    )
    return _submit(conn, erp, registry, draft, stamp)


def load_persons(conn: Connection) -> dict[str, Person]:
    """The authority table, read in one transaction. A NULL limit counts as zero (fails closed)."""
    rows = _rows(conn, "SELECT user_code, roles, limit_eur, enabled FROM ops.action_authority", ())
    users = [
        {
            "user_code": str(row[0]),
            "roles": list(row[1]),
            "limit_eur": str(row[2]) if row[2] is not None else "0",
            "enabled": bool(row[3]),
        }
        for row in rows
    ]
    return authority.load_persons({"users": users})


def _submit(
    conn: Connection,
    erp: ErpPort,
    registry: Registry,
    draft: Draft,
    stamp: datetime,
) -> Outcome:
    spec = _spec(registry, draft.action_type)
    draft = replace(draft, params=draft_params(draft.action_type, draft.params, draft.approver))
    with conn.transaction():
        _insert_requested(conn, draft, stamp)
    actor = actor_for(draft.action_type, draft.requester, draft.approver)
    requires_confirmation = bool(getattr(spec, "requires_confirmation", False))
    ctx = ActionContext(
        action_id=draft.action_id,
        action_type=draft.action_type,
        target=draft.target,
        on_behalf_of=actor,
        params=draft.params,
        reason=draft.reason,
        scenario_ts=draft.scenario_ts,
    )
    pre = read_precheck(erp, spec, ctx)
    draft = replace(draft, requester=effective_requester(draft.action_type, draft.requester, pre))
    second = draft.params.get("second_approver")
    with conn.transaction():
        persons = load_persons(conn)
        verdict = decide(
            pre,
            draft.action_type,
            actor,
            draft.approver,
            draft.requester,
            persons,
            second if isinstance(second, str) else None,
            requires_confirmation=requires_confirmation,
            confirmed=draft.confirmed,
            is_undo=draft.is_undo,
        )
        if verdict.accepted:
            _accept(conn, draft, actor, verdict, stamp)
            return Outcome(draft.action_id, State.ACCEPTED, verdict.reason)
        audit_id = _refuse(conn, draft, actor, verdict, stamp)
        return Outcome(draft.action_id, State.REFUSED, verdict.reason, audit_id)


def _accept(conn: Connection, draft: Draft, actor: str, verdict: Verdict, stamp: datetime) -> None:
    pre = verdict.pre
    if pre is None or pre.modified is None:  # decide() only accepts a locked pre-check
        raise RuntimeError("an accepted action must carry a locked pre-check")
    payload: dict[str, Any] = {
        "action_type": draft.action_type.value,
        "target": draft.target,
        "on_behalf_of": actor,
        "params": plain(strip_secrets(draft.params)),
        "reason": draft.reason,
        "scenario_ts": draft.scenario_ts,
        "modified": pre.modified,
        "before": plain(pre.before),
        "correlation_id": draft.action_id,
        "ai_assisted": draft.ai_assisted,
        "exception_id": draft.exception_id,
        "requester": draft.requester,
        "approver": draft.approver,
    }
    with conn.transaction():
        move_action(conn, draft.action_id, State.REQUESTED, State.ACCEPTED)
        enqueue(conn, draft.action_id, draft.action_type.value, payload, now=stamp)


def _refuse_unexecuted(
    conn: Connection, draft: Draft, actor: str, reason: str, stamp: datetime
) -> Outcome:
    """Record a request that never reached the pre-check as REFUSED, with its audit row."""
    with conn.transaction():
        _insert_requested(conn, draft, stamp)
    with conn.transaction():
        audit_id = _refuse(conn, draft, actor, Verdict(accepted=False, reason=reason), stamp)
    return Outcome(draft.action_id, State.REFUSED, reason, audit_id)


def _refuse(conn: Connection, draft: Draft, actor: str, verdict: Verdict, stamp: datetime) -> str:
    pre = verdict.pre
    with conn.transaction():
        move_action(conn, draft.action_id, State.REQUESTED, State.REFUSED)
        return append(
            conn,
            draft.action_id,
            audit_body(
                kind="refusal",
                action_type=draft.action_type.value,
                step=draft.action_type.value,
                target=draft.target,
                on_behalf_of=actor,
                params=draft.params,
                reason=draft.reason,
                scenario_ts=draft.scenario_ts,
                response_code=None,
                correlation_id=draft.action_id,
                ai_assisted=draft.ai_assisted,
                exception_id=draft.exception_id,
                before={} if pre is None else pre.before,
                after={},
                decision=verdict.reason,
            ),
            now=stamp,
        )


def _insert_requested(conn: Connection, draft: Draft, stamp: datetime) -> None:
    fields: dict[str, Any] = {
        "id": draft.action_id,
        "_src_system": "ct",
        "_src_record_id": draft.action_id,
        "_load_id": LOAD_ID,
        "_loaded_at": stamp,
        "org_id": draft.org_id,
        "action_type": draft.action_type.value,
        "state": State.REQUESTED.value,
        "requester_id": draft.requester,
        "approver_id": draft.approver,
        "ai_assisted": draft.ai_assisted,
        "of_action_id": draft.of_action_id,
        "target_key": draft.target,
        "reason": draft.reason,
        "exception_id": draft.exception_id,
    }
    conn.execute(
        "INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,"
        " org_id, action_type, state, requester_id, approver_id, ai_assisted, of_action_id,"
        " target_key, reason, exception_id)"
        " VALUES (%(id)s, %(_src_system)s, %(_src_record_id)s, %(_load_id)s, %(_loaded_at)s,"
        " %(_ont_hash)s, %(org_id)s, %(action_type)s, %(state)s, %(requester_id)s,"
        " %(approver_id)s, %(ai_assisted)s, %(of_action_id)s, %(target_key)s, %(reason)s,"
        " %(exception_id)s)",
        {**fields, "_ont_hash": action_hash(fields)},
    )


def move_action(conn: Connection, action_id: str, source: State, target: State) -> None:
    """Move an action to another state and recompute its `_ont_hash` in the same statement's
    transaction (C5): the hash always describes the row as it now stands."""
    if not can_move(source, target):
        raise ValueError(f"an action cannot move from {source.value} to {target.value}")
    row = conn.execute(
        # the column names are the fixed ACTION_FIELDS tuple, never a value
        f"SELECT {', '.join(ACTION_FIELDS)} FROM ont.action WHERE id = %s AND state = %s",  # noqa: S608
        (action_id, source.value),
    ).fetchone()
    if row is None:
        raise RuntimeError("the action changed state while the service held it")
    fields: dict[str, object] = dict(zip(ACTION_FIELDS, row, strict=True))
    fields["state"] = target.value
    result = conn.execute(
        "UPDATE ont.action SET state = %s, _ont_hash = %s WHERE id = %s AND state = %s",
        (target.value, action_hash(fields), action_id, source.value),
    )
    if result.rowcount != 1:
        raise RuntimeError("the action changed state while the service held it")


def _rows(conn: Connection, sql: str, params: tuple[object, ...]) -> list[tuple[Any, ...]]:
    with conn.transaction():
        return [cast(tuple[Any, ...], row) for row in conn.execute(sql, params).fetchall()]


def _spec(registry: Registry, action_type: ActionType) -> ActionSpec:
    spec = registry.get(action_type)
    if spec is None:
        raise ValueError(f"no catalogue entry for {action_type.value}")
    return spec


def _new_action_id() -> str:
    return f"act.ct.{uuid.uuid4().hex}"


def _utc_now() -> datetime:
    return datetime.now(UTC)
