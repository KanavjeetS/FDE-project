"""Triage and clock writes of the action service (PHASE_6_PLAN W4; task 6.1).

Triage (assign, snooze, dismiss) and the replay clock (freeze, advance) go through the action
service, so every change has an `ont.action` row and an audit row from the single audit writer
(PHASE_5 A2, A3). An accepted write is EXECUTED at once and runs in one transaction with its status
change and its triage row; it queues no outbox row and calls no ERPNext. A refused write is recorded
as REFUSED with its refusal audit row, and changes nothing else.

`parse_triage` and `parse_clock` only shape the request. The authority (`actor_refusal`,
`triage_refusal`, `clock_refusal`) decides. Authority refusals use the `Reason` values of
`ct_actions.authority` (lower case, as the service records them); the rules of this module use
fixed upper-case codes, like the service's own (ERP_UNAVAILABLE, NO_LOCK).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

import psycopg

from ct_actions import service
from ct_actions.audit_writer import LOAD_ID, append, audit_body
from ct_actions.authority import NON_PERSON_NAMES, Person, Reason, Role
from ct_actions.states import State

Connection = psycopg.Connection[tuple[object, ...]]

TRIAGE_OPS: Final[Mapping[str, tuple[str, str]]] = {
    "assign": ("TRIAGE_ASSIGN", "ASSIGNED"),
    "snooze": ("TRIAGE_SNOOZE", "SNOOZED"),
    "dismiss": ("TRIAGE_DISMISS", "DISMISSED"),
}
CLOCK_OPS: Final = ("freeze", "advance")
CLOCK_ACTION: Final = "CLOCK_SET"
CLOCK_TARGET: Final = "clock:main"
DISMISS_LABELS: Final = ("WITHIN_TOLERANCE", "KNOWN_SUPPLIER_PRACTICE", "DATA_ERROR")
TRIAGE_ROLES: Final = frozenset({Role.AP_CLERK, Role.AP_MANAGER, Role.BUYER})
CLOSED_STATUSES: Final = frozenset({"DISMISSED", "RESOLVED"})
CLOCK_ADMINS_ENV: Final = "CT_CLOCK_ADMINS"
DEFAULT_CLOCK_ADMINS: Final = frozenset({"mia.manager"})
MAX_ADVANCE_DAYS: Final = 3650
MAX_NOTE: Final = 2000
EXCEPTION_ID: Final = re.compile(r"exc\.[a-z0-9]+\.[A-Za-z0-9._@-]+")
_ISO_UTC: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")


class InvalidRequest(ValueError):
    """A field of the request breaks the contract. The message is the field name only."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


@dataclass(frozen=True)
class TriageRequest:
    exception_id: str
    op: str  # assign, snooze or dismiss
    actor: str
    label: str | None  # dismiss only: one of DISMISS_LABELS
    until: datetime | None  # snooze only: a UTC instant in the future
    note: str | None


@dataclass(frozen=True)
class ClockRequest:
    op: str  # freeze or advance
    actor: str
    days: int | None  # advance only: whole days, 1 to MAX_ADVANCE_DAYS


@dataclass(frozen=True)
class WriteOutcome:
    action_id: str
    state: State  # EXECUTED or REFUSED
    reason: str
    audit_id: str | None


def parse_triage(payload: Mapping[str, Any], *, now: datetime) -> TriageRequest:
    """The triage request of a body, or InvalidRequest naming the first field that breaks a rule."""
    exception_id = payload.get("exception_id")
    if (
        not isinstance(exception_id, str)
        or len(exception_id) > 200
        or EXCEPTION_ID.fullmatch(exception_id) is None
    ):
        raise InvalidRequest("exception_id")
    op = payload.get("op")
    if not isinstance(op, str) or op not in TRIAGE_OPS:
        raise InvalidRequest("op")
    actor = _actor(payload)
    note = payload.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE):
        raise InvalidRequest("note")
    label: str | None = None
    until: datetime | None = None
    if op == "snooze":
        until = _until(payload.get("until"), now)
    if op == "dismiss":
        label_value = payload.get("label")
        if not isinstance(label_value, str) or label_value not in DISMISS_LABELS:
            raise InvalidRequest("label")
        label = label_value
    return TriageRequest(exception_id, op, actor, label, until, note)


def parse_clock(payload: Mapping[str, Any]) -> ClockRequest:
    """The clock request of a body: freeze takes no value, advance takes whole days."""
    actor = _actor(payload)
    op = payload.get("op")
    if not isinstance(op, str) or op not in CLOCK_OPS:
        raise InvalidRequest("op")
    value = payload.get("value")
    if op == "advance":
        if type(value) is not int or not 1 <= value <= MAX_ADVANCE_DAYS:
            raise InvalidRequest("value")
        return ClockRequest(op, actor, value)
    if value is not None:
        raise InvalidRequest("value")
    return ClockRequest(op, actor, None)


def clock_admins(environ: Mapping[str, str]) -> frozenset[str]:
    """The people who may change the clock: CT_CLOCK_ADMINS (comma separated), else mia.manager."""
    names = frozenset(
        part.strip() for part in environ.get(CLOCK_ADMINS_ENV, "").split(",") if part.strip()
    )
    return names or DEFAULT_CLOCK_ADMINS


def actor_refusal(
    actor: str, persons: Mapping[str, Person], roles: frozenset[Role] | None
) -> str | None:
    """Why `actor` may not act: not a person, unknown, disabled, or without one of `roles`.

    None when it may. `roles` None means any enabled person."""
    if actor.strip().lower() in NON_PERSON_NAMES:
        return Reason.NOT_A_PERSON.value
    person = persons.get(actor)
    if person is None:
        return Reason.UNKNOWN_PERSON.value
    if not person.enabled:
        return Reason.DISABLED_PERSON.value
    if roles is not None and not person.roles & roles:
        return Reason.ROLE_MISSING.value
    return None


def triage_refusal(op: str, actor: str, status: str, persons: Mapping[str, Person]) -> str | None:
    """The authority first, then the status rule: a dismissed or resolved exception stays closed."""
    refusal = actor_refusal(actor, persons, TRIAGE_ROLES)
    if refusal is not None:
        return refusal
    if status in CLOSED_STATUSES:
        return "EXCEPTION_CLOSED"
    return None


def clock_refusal(actor: str, admins: frozenset[str], persons: Mapping[str, Person]) -> str | None:
    if actor not in admins:
        return "NOT_CLOCK_ADMIN"
    return actor_refusal(actor, persons, None)


@dataclass(frozen=True)
class Idempotency:
    """An `Idempotency-Key` of a triage or clock write, with the sha256 of its body (review
    finding 5). The key lives in ops.webhook_request, the ledger of the webhook too."""

    key: str
    digest: str


class IdempotencyConflict(ValueError):
    """The key was used before with another body. Nothing is written; the message is fixed."""


STORED_SQL: Final = "SELECT body_sha256, action_id FROM ops.webhook_request WHERE of_action_id = %s"
FIRST_SQL: Final = (
    "SELECT a.state, r.id, p.payload->>'decision' FROM ont.action a"
    " LEFT JOIN ont.audit_record r ON r.action_key = a.id"
    " LEFT JOIN ops.audit_payload p ON p.audit_id = r.id"
    " WHERE a.id = %s ORDER BY r.created_at LIMIT 1"
)
RECORD_SQL: Final = (
    "INSERT INTO ops.webhook_request (of_action_id, body_sha256, action_id) VALUES (%s, %s, %s)"
)


def triage(
    conn: Connection,
    req: TriageRequest,
    *,
    org_id: str,
    now: datetime | None = None,
    idempotency: Idempotency | None = None,
) -> WriteOutcome:
    """Triage one exception. With an `idempotency` key, a retry of the same body gets the first
    answer and writes nothing; the same key with another body is IdempotencyConflict."""
    if idempotency is None:
        return _triage_once(conn, req, org_id=org_id, now=now)
    with conn.transaction():
        return _settled_once(
            conn, idempotency, lambda: _triage_once(conn, req, org_id=org_id, now=now)
        )


def clock(
    conn: Connection,
    req: ClockRequest,
    *,
    org_id: str,
    admins: frozenset[str],
    now: datetime | None = None,
    idempotency: Idempotency | None = None,
) -> WriteOutcome:
    """Freeze or advance the replay clock, idempotent as `triage` is."""
    if idempotency is None:
        return _clock_once(conn, req, org_id=org_id, admins=admins, now=now)
    with conn.transaction():
        return _settled_once(
            conn,
            idempotency,
            lambda: _clock_once(conn, req, org_id=org_id, admins=admins, now=now),
        )


def _settled_once(
    conn: Connection, key: Idempotency, write: Callable[[], WriteOutcome]
) -> WriteOutcome:
    """Run `write` once per key. The key's lock is held to the end of the caller's transaction,
    so two retries cannot both write. The first answer is recorded in the ledger in that
    transaction."""
    # the webhook path (api.settle_submission) locks the same id the same way: one lock per key,
    # so a webhook and a triage with one key cannot both miss the row and both insert it
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key(key.key),))
    stored = conn.execute(STORED_SQL, (key.key,)).fetchone()
    if stored is not None:
        if not hmac.compare_digest(str(stored[0]), key.digest):
            raise IdempotencyConflict("the Idempotency-Key was used with another body")
        return _first_answer(conn, str(stored[1]))
    outcome = write()
    conn.execute(RECORD_SQL, (key.key, key.digest, outcome.action_id))
    return outcome


def _first_answer(conn: Connection, action_id: str) -> WriteOutcome:
    """The answer a first write gave: its state, its refusal reason (or allowed), its audit id."""
    row = conn.execute(FIRST_SQL, (action_id,)).fetchone()
    if row is None:
        raise LookupError("the ledger names an action that is not there")
    state, audit_id, decision = row
    reason = Reason.ALLOWED.value if decision is None else str(decision)
    return WriteOutcome(
        action_id,
        State(str(state)),
        reason,
        None if audit_id is None else str(audit_id),
    )


def _triage_once(
    conn: Connection,
    req: TriageRequest,
    *,
    org_id: str,
    now: datetime | None = None,
) -> WriteOutcome:
    """Triage one exception: one action row, the status, the triage row and one audit row, in one
    transaction. LookupError (and nothing written) when the exception does not exist."""
    stamp = now if now is not None else datetime.now(UTC)
    action_id = _new_action_id()
    action_type, new_status = TRIAGE_OPS[req.op]
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key(f"triage:{req.exception_id}"),))
        row = conn.execute(
            "SELECT status, subject_key FROM ont.exception WHERE id = %s", (req.exception_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"no exception {req.exception_id}")
        status, subject = str(row[0]), str(row[1])
        params: dict[str, Any] = {"op": req.op, "label": req.label, "until": req.until}
        refusal = triage_refusal(req.op, req.actor, status, service.load_persons(conn))
        if refusal is not None:
            return _refuse(
                conn,
                action_id=action_id,
                action_type=action_type,
                org_id=org_id,
                target=subject,
                actor=req.actor,
                exception_id=req.exception_id,
                reason=refusal,
                params={**params, "note": req.note},
                note=req.note,
                stamp=stamp,
            )
        _insert_action(
            conn,
            action_id=action_id,
            org_id=org_id,
            action_type=action_type,
            state=State.EXECUTED.value,
            requester=req.actor,
            target=subject,
            reason=req.note,
            exception_id=req.exception_id,
            stamp=stamp,
        )
        previous_owner = _triage_owner(conn, req.exception_id)
        owner = req.actor if req.op == "assign" else previous_owner
        conn.execute(
            "UPDATE ont.exception SET status = %s WHERE id = %s", (new_status, req.exception_id)
        )
        conn.execute(
            "INSERT INTO ops.exception_triage (exception_id, owner, snoozed_until, dismiss_label,"
            " note, last_action_id, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (exception_id) DO UPDATE SET owner = EXCLUDED.owner,"
            " snoozed_until = EXCLUDED.snoozed_until, dismiss_label = EXCLUDED.dismiss_label,"
            " note = EXCLUDED.note, last_action_id = EXCLUDED.last_action_id,"
            " updated_at = EXCLUDED.updated_at",
            (
                req.exception_id,
                owner,
                req.until if req.op == "snooze" else None,
                req.label if req.op == "dismiss" else None,
                req.note,
                action_id,
                stamp,
            ),
        )
        audit_id = append(
            conn,
            action_id,
            audit_body(
                kind="triage",
                action_type=action_type,
                step=action_type,
                target=subject,
                on_behalf_of=req.actor,
                params=params,
                reason=req.note,
                scenario_ts=None,
                response_code=None,
                correlation_id=action_id,
                ai_assisted=False,
                exception_id=req.exception_id,
                before={"status": status, "owner": previous_owner},
                after={"status": new_status, "owner": owner},
                decision=Reason.ALLOWED.value,
            ),
            now=stamp,
        )
    return WriteOutcome(action_id, State.EXECUTED, Reason.ALLOWED.value, audit_id)


def _clock_once(
    conn: Connection,
    req: ClockRequest,
    *,
    org_id: str,
    admins: frozenset[str],
    now: datetime | None = None,
) -> WriteOutcome:
    """Freeze or advance the replay clock (ops.clock, one row). Advance keeps the mode, as
    ct_logic.clock.advance does; freeze keeps as_of. A missing clock row is refused, not created."""
    stamp = now if now is not None else datetime.now(UTC)
    action_id = _new_action_id()
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key("clock:main"),))
        row = conn.execute("SELECT as_of, mode FROM ops.clock WHERE id = 'main'").fetchone()
        refusal = clock_refusal(req.actor, admins, service.load_persons(conn))
        if refusal is None and row is None:
            refusal = "CLOCK_MISSING"
        params: dict[str, Any] = {"op": req.op, "days": req.days}
        if refusal is not None or row is None:
            return _refuse(
                conn,
                action_id=action_id,
                action_type=CLOCK_ACTION,
                org_id=org_id,
                target=CLOCK_TARGET,
                actor=req.actor,
                exception_id=None,
                reason=refusal or "CLOCK_MISSING",
                params=params,
                note=None,
                stamp=stamp,
            )
        before_as_of, before_mode = cast(datetime, row[0]), str(row[1])
        if req.op == "freeze":
            after_as_of, after_mode = before_as_of, "FROZEN"
        else:
            after_as_of, after_mode = before_as_of + timedelta(days=req.days or 0), before_mode
        _insert_action(
            conn,
            action_id=action_id,
            org_id=org_id,
            action_type=CLOCK_ACTION,
            state=State.EXECUTED.value,
            requester=req.actor,
            target=CLOCK_TARGET,
            reason=None,
            exception_id=None,
            stamp=stamp,
        )
        conn.execute(
            "UPDATE ops.clock SET as_of = %s, mode = %s, updated_run_id = NULL, updated_at = %s"
            " WHERE id = 'main'",
            (after_as_of, after_mode, stamp),
        )
        audit_id = append(
            conn,
            action_id,
            audit_body(
                kind="clock",
                action_type=CLOCK_ACTION,
                step=CLOCK_ACTION,
                target=CLOCK_TARGET,
                on_behalf_of=req.actor,
                params=params,
                reason=None,
                scenario_ts=None,
                response_code=None,
                correlation_id=action_id,
                ai_assisted=False,
                exception_id=None,
                before={"as_of": before_as_of, "mode": before_mode},
                after={"as_of": after_as_of, "mode": after_mode},
                decision=Reason.ALLOWED.value,
            ),
            now=stamp,
        )
    return WriteOutcome(action_id, State.EXECUTED, Reason.ALLOWED.value, audit_id)


def _refuse(
    conn: Connection,
    *,
    action_id: str,
    action_type: str,
    org_id: str,
    target: str,
    actor: str,
    exception_id: str | None,
    reason: str,
    params: Mapping[str, Any],
    note: str | None,
    stamp: datetime,
) -> WriteOutcome:
    """A REFUSED action row and its refusal audit row. Nothing else is written."""
    _insert_action(
        conn,
        action_id=action_id,
        org_id=org_id,
        action_type=action_type,
        state=State.REFUSED.value,
        requester=actor,
        target=target,
        reason=note,
        exception_id=exception_id,
        stamp=stamp,
    )
    audit_id = append(
        conn,
        action_id,
        audit_body(
            kind="refusal",
            action_type=action_type,
            step=action_type,
            target=target,
            on_behalf_of=actor,
            params=params,
            reason=note,
            scenario_ts=None,
            response_code=None,
            correlation_id=action_id,
            ai_assisted=False,
            exception_id=exception_id,
            before={},
            after={},
            decision=reason,
        ),
        now=stamp,
    )
    return WriteOutcome(action_id, State.REFUSED, reason, audit_id)


def _insert_action(
    conn: Connection,
    *,
    action_id: str,
    org_id: str,
    action_type: str,
    state: str,
    requester: str,
    target: str,
    reason: str | None,
    exception_id: str | None,
    stamp: datetime,
) -> None:
    """One ont.action row, hashed the way the service hashes its rows (service.action_hash)."""
    fields: dict[str, Any] = {
        "id": action_id,
        "_src_system": "ct",
        "_src_record_id": action_id,
        "_load_id": LOAD_ID,
        "_loaded_at": stamp,
        "org_id": org_id,
        "action_type": action_type,
        "state": state,
        "requester_id": requester,
        "approver_id": None,
        "ai_assisted": False,
        "of_action_id": None,
        "target_key": target,
        "reason": reason,
        "exception_id": exception_id,
    }
    conn.execute(
        "INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,"
        " org_id, action_type, state, requester_id, approver_id, ai_assisted, of_action_id,"
        " target_key, reason, exception_id)"
        " VALUES (%(id)s, %(_src_system)s, %(_src_record_id)s, %(_load_id)s, %(_loaded_at)s,"
        " %(_ont_hash)s, %(org_id)s, %(action_type)s, %(state)s, %(requester_id)s,"
        " %(approver_id)s, %(ai_assisted)s, %(of_action_id)s, %(target_key)s, %(reason)s,"
        " %(exception_id)s)",
        {**fields, "_ont_hash": service.action_hash(fields)},
    )


def _triage_owner(conn: Connection, exception_id: str) -> str | None:
    row = conn.execute(
        "SELECT owner FROM ops.exception_triage WHERE exception_id = %s", (exception_id,)
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _actor(payload: Mapping[str, Any]) -> str:
    actor = payload.get("actor_id")
    if not isinstance(actor, str) or not actor.strip():
        raise InvalidRequest("actor_id")
    return actor


def _until(value: object, now: datetime) -> datetime:
    if not isinstance(value, str) or _ISO_UTC.fullmatch(value) is None:
        raise InvalidRequest("until")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InvalidRequest("until") from exc
    if parsed.utcoffset() is None or parsed <= now:
        raise InvalidRequest("until")
    return parsed.astimezone(UTC)


def _new_action_id() -> str:
    return f"act.ct.{uuid.uuid4().hex}"


def _lock_key(name: str) -> int:
    """A signed 64-bit key for pg_advisory_xact_lock, from a fixed name (as api.py does)."""
    digest = hashlib.sha256(name.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)
