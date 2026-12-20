"""The outbox worker (PHASE_5_PLAN A7, A8; gates G5.2, G5.6, G5.7).

`run_row` decides one claimed row without touching the database: it looks the action up before any
retry (and before a FAILED recorded after a later call), re-reads the document against the lock
taken at acceptance, drives the ERPNext call through the retry policy, and reports a `Settlement`.
`run_once` claims rows and writes each settlement in one transaction: the outbox state, the action
state, and one audit record (plus the compensated original, when the action is an undo).

Entry point: `python -m ct_actions.worker` (loop) or `python -m ct_actions.worker --once`.
Log lines are fixed templates with ids and exception class names only; no key, secret, token or
password is ever logged.
"""

from __future__ import annotations

import argparse
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, cast

import psycopg

from ct_actions.audit_writer import append, audit_body
from ct_actions.authority import ActionType
from ct_actions.catalogue import REGISTRY
from ct_actions.config import Settings
from ct_actions.db import connect_actions
from ct_actions.erp import ErpClient
from ct_actions.hold_mirror import HELD_AFTER, mirror_error, mirror_hold
from ct_actions.outbox import OutboxRow, claim_next, finish, reschedule
from ct_actions.ports import (
    ActionContext,
    ActionSpec,
    ErpError,
    ErpPort,
    ErpRefused,
    ErpTimeout,
    ErpTransient,
)
from ct_actions.retry import MAX_ATTEMPTS, Attempt, delay_seconds, drive
from ct_actions.service import Registry, move_action
from ct_actions.states import State

Connection = psycopg.Connection[tuple[object, ...]]
Kind = Literal["sent", "done", "failed", "later"]
log = logging.getLogger("ct_actions.worker")

CONFIRMED: Final = "CONFIRMED"  # the effect was found in ERPNext: a done effect is a success
OK: Final = "OK"
INTERNAL: Final = "INTERNAL"  # an unexpected exception in the row, never its text
NO_LOCK: Final = "NO_LOCK"
STALE: Final = "STALE"
ERP_UNAVAILABLE: Final = "ERP_UNAVAILABLE"
NO_SPEC: Final = "NO_SPEC"


@dataclass(frozen=True)
class Settlement:
    kind: Kind
    reason: str
    response_code: int | None = None
    before: Mapping[str, Any] = field(default_factory=dict)
    after: Mapping[str, Any] = field(default_factory=dict)
    retry_after_s: float | None = None
    secondary_failed: str | None = None  # the best-effort step that failed (ToDo, Comment)


def run_row(
    spec: ActionSpec,
    erp: ErpPort,
    ctx: ActionContext,
    *,
    locked: str | None,
    prior: int,
    claims: int,
    sleep: Callable[[float], None],
) -> Settlement:
    """Decide one row. `prior` is attempts before this claim, `claims` the count after it."""
    if locked is None:
        return Settlement("failed", NO_LOCK)
    if prior > 0 and _looked_up(spec, erp, ctx):
        return Settlement("done", CONFIRMED, secondary_failed=_secondary_gap(spec, erp, ctx))
    try:
        pre = spec.precheck(erp, ctx)
    except ErpError:
        if claims >= MAX_ATTEMPTS:
            return Settlement("failed", ERP_UNAVAILABLE)
        return Settlement("later", ERP_UNAVAILABLE, retry_after_s=delay_seconds(claims))
    if not pre.ok:
        return Settlement("failed", pre.reason_code, before=pre.before)
    if pre.modified != locked:
        return Settlement("failed", STALE, before=pre.before)

    attempts: list[Attempt] = []
    summary: dict[str, Any] = {}

    def call() -> Attempt:
        outcome = _attempt(spec, erp, ctx, summary)
        attempts.append(outcome)
        return outcome

    result = drive(call, found=lambda: _looked_up(spec, erp, ctx), sleep=sleep)
    last = attempts[-1]
    if last.status == 200:
        return Settlement(
            "sent",
            OK,
            200,
            before=pre.before,
            after=_after(summary),
            secondary_failed=_summary_gap(summary),
        )
    if result.done:
        return Settlement(
            "done",
            CONFIRMED,
            before=pre.before,
            secondary_failed=_secondary_gap(spec, erp, ctx),
        )
    return Settlement("failed", _failure_code(last), last.status, before=pre.before)


def unexpected_settlement(claims: int) -> Settlement:
    """A row whose decision raised outside the ERPNext error classes. It is retried later with the
    fixed reason INTERNAL, and failed (with its audit row) once the attempts are used up."""
    if claims >= MAX_ATTEMPTS:
        return Settlement("failed", INTERNAL)
    return Settlement("later", INTERNAL, retry_after_s=delay_seconds(claims))


def run_once(
    conn: Connection,
    erp: ErpPort,
    registry: Registry,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
    lease_s: int = 300,
    limit: int = 10,
    action_id: str | None = None,
) -> int:
    """Claim and settle up to `limit` due rows (only those of `action_id` when given). Returns the
    number of rows it handled. Each settlement is written in its own transaction."""
    handled = 0
    for _ in range(limit):
        stamp = now()
        row = claim_next(conn, now=stamp, lease_s=lease_s, action_id=action_id)
        if row is None:
            break
        try:
            _handle(conn, erp, registry, row, stamp, sleep)
        except Exception as exc:  # one row never stops the pass; the class name only
            log.error("outbox %s could not be settled: %s", row.id, type(exc).__name__)
        handled += 1
    return handled


def audit_for(
    ctx: ActionContext,
    settlement: Settlement,
    *,
    step: str,
    ai_assisted: bool,
    exception_id: str | None,
    mirror: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The audit payload of one settlement (kind names the write, the lookup or the failure).

    `mirror` is the ont.invoice.on_hold result of a hold or release (hold_mirror.mirror_hold). It is
    kept under its own key, so a row with no matching invoice is still recorded (ADR-25)."""
    kind = {"sent": "erpnext_write", "done": "confirmed_by_lookup", "failed": "failure"}.get(
        settlement.kind, "failure"
    )
    payload = audit_body(
        kind=kind,
        action_type=ctx.action_type.value,
        step=step,
        target=ctx.target,
        on_behalf_of=ctx.on_behalf_of,
        params=ctx.params,
        reason=ctx.reason,
        scenario_ts=ctx.scenario_ts,
        response_code=settlement.response_code,
        correlation_id=ctx.action_id,
        ai_assisted=ai_assisted,
        exception_id=exception_id,
        before=settlement.before,
        after=settlement.after,
        decision=settlement.reason,
    )
    if settlement.secondary_failed is not None:
        payload["secondary_failed"] = settlement.secondary_failed
    if mirror is not None:
        payload["ont_invoice_hold"] = dict(mirror)
    return payload


def _handle(
    conn: Connection,
    erp: ErpPort,
    registry: Registry,
    row: OutboxRow,
    stamp: datetime,
    sleep: Callable[[float], None],
) -> None:
    ctx = _context(row)
    ai_assisted = bool(row.payload.get("ai_assisted", False))
    exception_id = _optional_str(row.payload.get("exception_id"))
    spec = registry.get(ctx.action_type)
    claims = row.attempts + 1
    try:
        if spec is None:
            settlement = Settlement("failed", NO_SPEC)
        else:
            settlement = run_row(
                spec,
                erp,
                ctx,
                locked=_optional_str(row.payload.get("modified")),
                prior=row.attempts,
                claims=claims,
                sleep=sleep,
            )
    except Exception as exc:
        log.error("outbox %s raised %s for action %s", row.id, type(exc).__name__, ctx.action_id)
        settlement = unexpected_settlement(claims)
    try:
        _settle(conn, row, ctx, settlement, stamp, ai_assisted, exception_id)
    except psycopg.Error as exc:
        if not _gives_up_mirror(ctx, settlement, claims):
            raise  # the row stays pending under its lease; the next claim settles it again
        # The last claim: a hold or release whose ERPNext effect is done must not stay ACCEPTED
        # with no audit record because ont.invoice cannot be written. Settle it without the
        # mirror and record the error; an error outside the mirror is raised again here.
        log.error(
            "outbox %s settled without the ont.invoice hold after %s claims: %s",
            row.id,
            claims,
            type(exc).__name__,
        )
        _settle(
            conn,
            row,
            ctx,
            settlement,
            stamp,
            ai_assisted,
            exception_id,
            mirror_failure=exc,
        )


def _gives_up_mirror(ctx: ActionContext, settlement: Settlement, claims: int) -> bool:
    """Whether a failed settle is retried without the ont.invoice write: only for a written hold or
    release, and only once the attempts are used up (MAX_ATTEMPTS claims)."""
    return (
        settlement.kind in ("sent", "done")
        and ctx.action_type in HELD_AFTER
        and claims >= MAX_ATTEMPTS
    )


def _settle(
    conn: Connection,
    row: OutboxRow,
    ctx: ActionContext,
    settlement: Settlement,
    stamp: datetime,
    ai_assisted: bool,
    exception_id: str | None,
    *,
    mirror_failure: psycopg.Error | None = None,
) -> None:
    if settlement.kind == "later":
        if settlement.retry_after_s is None:
            raise RuntimeError("a retry needs a delay")
        reschedule(conn, row.id, next_at=stamp + timedelta(seconds=settlement.retry_after_s))
        log.info("outbox %s retry scheduled for action %s", row.id, ctx.action_id)
        return
    written = settlement.kind in ("sent", "done")
    with conn.transaction():
        finish(conn, row.id, settlement.kind, settlement.response_code)
        move_action(
            conn,
            ctx.action_id,
            State.ACCEPTED,
            State.EXECUTED if written else State.FAILED,
        )
        # ADR-25: a hold or release that reached EXECUTED also sets ont.invoice.on_hold, in this
        # transaction, so the state, the mirror and the audit record commit together.
        # `mirror_failure` is set only on the last claim, after the write failed on every one.
        if not written:
            mirror = None
        elif mirror_failure is not None:
            mirror = mirror_error(ctx, mirror_failure)
        else:
            mirror = mirror_hold(conn, ctx)
        append(
            conn,
            ctx.action_id,
            audit_for(
                ctx,
                settlement,
                step=row.step,
                ai_assisted=ai_assisted,
                exception_id=exception_id,
                mirror=mirror,
            ),
            now=stamp,
        )
        original = _of_action(conn, ctx.action_id) if written else None
        if original is not None:
            move_action(conn, original, State.EXECUTED, State.UNDONE)
    log.info("outbox %s settled %s for action %s", row.id, settlement.kind, ctx.action_id)


def _attempt(
    spec: ActionSpec, erp: ErpPort, ctx: ActionContext, summary: dict[str, Any]
) -> Attempt:
    """One ERPNext write as a retry attempt. The summary is kept for the audit."""
    try:
        summary.clear()
        summary.update(dict(spec.execute(erp, ctx)))
    except ErpTimeout:
        return Attempt(status=None, timed_out=True)
    except ErpTransient as exc:
        return Attempt(status=_status(exc))
    except ErpRefused as exc:
        return Attempt(status=_status(exc) or 400)
    except ErpError as exc:
        # The base class (for example "bad_response": a 2xx with an unreadable body) is an
        # outcome we cannot read, so it is unknown and gets a lookup, never a success. Only a
        # 4xx status fails fast.
        status = _status(exc)
        if status is not None and 400 <= status < 500:
            return Attempt(status=status)
        return Attempt(status=None)
    return Attempt(status=200)


def _looked_up(spec: ActionSpec, erp: ErpPort, ctx: ActionContext) -> bool:
    """Whether ERPNext already shows the effect. A failed lookup counts as not found."""
    try:
        return bool(spec.lookup_done(erp, ctx))
    except ErpError:
        return False


def _secondary_gap(spec: ActionSpec, erp: ErpPort, ctx: ActionContext) -> str | None:
    """The best-effort step still missing after a confirmed effect (for example the ToDo), read
    from the spec when it can tell. Never raises: it only labels the audit row."""
    gap = getattr(spec, "secondary_gap", None)
    if gap is None:
        return None
    try:
        found = gap(erp, ctx)
    except Exception:
        return None
    return found if isinstance(found, str) else None


def _summary_gap(summary: Mapping[str, Any]) -> str | None:
    value = summary.get("secondary_failed")
    return value if isinstance(value, str) else None


def _status(exc: ErpError) -> int | None:
    status = exc.status
    if status is not None and 100 <= status <= 599:
        return status
    return None


def _failure_code(attempt: Attempt) -> str:
    if attempt.timed_out:
        return "ERP_TIMEOUT"
    if attempt.status is None:
        return "ERP_NO_RESPONSE"
    if attempt.status == 429:
        return "ERP_RATE_LIMITED"
    if attempt.status >= 500:
        return ERP_UNAVAILABLE
    return "ERP_REFUSED"


def _after(summary: Mapping[str, Any]) -> Mapping[str, Any]:
    after = summary.get("after")
    if isinstance(after, Mapping):
        return cast(Mapping[str, Any], after)
    return dict(summary)


def _context(row: OutboxRow) -> ActionContext:
    payload = row.payload
    return ActionContext(
        action_id=row.action_id,
        action_type=ActionType(str(payload["action_type"])),
        target=str(payload["target"]),
        on_behalf_of=str(payload["on_behalf_of"]),
        params=cast(Mapping[str, Any], payload.get("params", {})),
        reason=_optional_str(payload.get("reason")),
        scenario_ts=_optional_str(payload.get("scenario_ts")),
    )


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _of_action(conn: Connection, action_id: str) -> str | None:
    with conn.transaction():
        row = conn.execute(
            "SELECT of_action_id FROM ont.action WHERE id = %s", (action_id,)
        ).fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


def main(argv: Sequence[str] | None = None) -> int:
    """Run the worker: a loop that sleeps between polls, or one pass with --once. A failed pass is
    logged by exception class name only and the loop goes on (after a reconnect when needed)."""
    parser = argparse.ArgumentParser(prog="python -m ct_actions.worker")
    parser.add_argument("--once", action="store_true", help="one pass over the due rows, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    conn = _open(settings)
    try:
        with ErpClient(settings.erp_url, settings.erp_key, settings.erp_secret) as erp:
            while True:
                handled = 0
                ok = False
                if conn is not None:
                    try:
                        handled = run_once(conn, erp, REGISTRY, lease_s=settings.lease_s)
                        ok = True
                    except Exception as exc:
                        log.error("worker pass failed: %s", type(exc).__name__)
                        conn = _reopen(conn, settings)
                if args.once:
                    if ok:
                        log.info("worker pass handled %s rows", handled)
                    return 0 if ok else 1
                if handled == 0:
                    time.sleep(settings.worker_poll_s)
    finally:
        if conn is not None:
            conn.close()


def _open(settings: Settings) -> Connection | None:
    try:
        return connect_actions(settings)
    except Exception as exc:
        log.error("worker could not connect: %s", type(exc).__name__)
        return None


def _reopen(conn: Connection, settings: Settings) -> Connection | None:
    with suppress(Exception):
        conn.close()
    return _open(settings)


if __name__ == "__main__":
    raise SystemExit(main())
