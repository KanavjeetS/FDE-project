"""The ont.invoice.on_hold write after a hold or release (ADR-25), with a scripted connection.

No database: the statements and their parameters are recorded, the rows are scripted, and a refusal
is raised as psycopg raises it. The live round trip (grant, savepoint, audit payload, the retry
after a lock timeout) is in test_hold_mirror_live.py under CT_ACTIONS_SCRATCH=1.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import psycopg
import pytest

from ct_actions import worker
from ct_actions.authority import ActionType
from ct_actions.db import Connection
from ct_actions.hold_mirror import mirror_hold
from ct_actions.outbox import OutboxRow
from ct_actions.ports import ActionContext
from ct_actions.states import State
from ct_actions.worker import Settlement, audit_for


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class ScriptedConn:
    """Records each statement, returns the scripted rows, and counts savepoints."""

    def __init__(
        self,
        rows: list[tuple[object, ...]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.rows: list[tuple[object, ...]] = [] if rows is None else rows
        self.error = error
        self.statements: list[tuple[str, tuple[object, ...]]] = []
        self.savepoints = 0

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> _Result:
        self.statements.append((sql, params))
        if self.error is not None:
            raise self.error
        return _Result(self.rows)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.savepoints += 1
        yield


def _conn(conn: ScriptedConn) -> Connection:
    return cast(Connection, conn)


def _ctx(action_type: ActionType, target: str = "ACC-PINV-2026-00224") -> ActionContext:
    return ActionContext(
        action_id="act.ct.mirror1",
        action_type=action_type,
        target=target,
        on_behalf_of="mia.manager",
        reason="duplicate check",
    )


def _refusal() -> psycopg.errors.CheckViolation:
    return psycopg.errors.CheckViolation("new row violates check constraint")


# --- the write itself ---


def test_a_hold_sets_on_hold_and_the_reason_as_hold_comment_for_the_org_and_erp_name() -> None:
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    result = mirror_hold(_conn(conn), _ctx(ActionType.HOLD_INVOICE))
    assert result == {"status": "updated", "on_hold": True}
    sql, params = conn.statements[0]
    assert sql.startswith("UPDATE ont.invoice SET on_hold = true, hold_comment = %s")
    assert "erp_name = %s" in sql
    assert "org_id = (SELECT org_id FROM ont.action WHERE id = %s)" in sql
    assert params == ("duplicate check", "ACC-PINV-2026-00224", "act.ct.mirror1")


def test_a_release_clears_on_hold_and_leaves_hold_comment_as_erpnext_does() -> None:
    # ERPNext unblock_invoice() clears on_hold only; the hold comment stays on the invoice.
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    result = mirror_hold(_conn(conn), _ctx(ActionType.RELEASE_INVOICE))
    assert result == {"status": "updated", "on_hold": False}
    sql, params = conn.statements[0]
    assert sql.startswith("UPDATE ont.invoice SET on_hold = false WHERE")
    assert "hold_comment" not in sql
    assert params == ("ACC-PINV-2026-00224", "act.ct.mirror1")


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_hold_without_a_reason_writes_no_comment_so_the_hold_check_refuses_it(
    reason: str | None,
) -> None:
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    ctx = replace(_ctx(ActionType.HOLD_INVOICE), reason=reason)
    mirror_hold(_conn(conn), ctx)
    assert conn.statements[0][1][0] is None


def test_the_hold_comment_is_the_reason_stripped() -> None:
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    mirror_hold(_conn(conn), replace(_ctx(ActionType.HOLD_INVOICE), reason="  dup  "))
    assert conn.statements[0][1][0] == "dup"


def test_an_undo_is_the_other_kind_of_action_and_goes_through_the_same_write() -> None:
    # The undo of a release is a hold_invoice action, and the undo of a hold a release_invoice.
    undo_of_release = mirror_hold(_conn(ScriptedConn(rows=[("x",)])), _ctx(ActionType.HOLD_INVOICE))
    undo_of_hold = mirror_hold(_conn(ScriptedConn(rows=[("x",)])), _ctx(ActionType.RELEASE_INVOICE))
    assert undo_of_release == {"status": "updated", "on_hold": True}
    assert undo_of_hold == {"status": "updated", "on_hold": False}


def test_no_matching_invoice_is_recorded_and_is_not_an_error() -> None:
    conn = ScriptedConn(rows=[])
    result = mirror_hold(_conn(conn), _ctx(ActionType.HOLD_INVOICE))
    assert result == {"status": "no_match", "on_hold": True}


@pytest.mark.parametrize(
    "action_type",
    [
        ActionType.APPROVE_PO,
        ActionType.HOLD_PO,
        ActionType.RAISE_PO,
        ActionType.SUPPLIER_QUERY,
        ActionType.CLOSE_QUERY,
        ActionType.DELETE_DRAFT_PO,
    ],
)
def test_other_action_types_touch_no_invoice(action_type: ActionType) -> None:
    conn = ScriptedConn(rows=[("x",)])
    assert mirror_hold(_conn(conn), _ctx(action_type)) is None
    assert conn.statements == []


@pytest.mark.parametrize(
    ("error", "sqlstate"),
    [
        (psycopg.errors.CheckViolation("check"), "23514"),
        (psycopg.errors.NotNullViolation("not null"), "23502"),
        (psycopg.errors.ForeignKeyViolation("foreign key"), "23503"),
    ],
)
def test_an_integrity_refusal_runs_in_a_savepoint_and_is_recorded_not_raised(
    error: Exception, sqlstate: str
) -> None:
    conn = ScriptedConn(error=error)
    result = mirror_hold(_conn(conn), _ctx(ActionType.HOLD_INVOICE))
    assert result is not None
    assert result["status"] == "refused"
    assert result["on_hold"] is True
    assert result["sqlstate"] == sqlstate
    assert conn.savepoints == 1


@pytest.mark.parametrize(
    "error",
    [
        psycopg.errors.LockNotAvailable("lock timeout"),
        psycopg.errors.DeadlockDetected("deadlock"),
        psycopg.errors.SerializationFailure("serialization"),
        psycopg.errors.InsufficientPrivilege("no grant"),
        psycopg.OperationalError("connection lost"),
    ],
)
def test_any_other_database_error_is_raised_so_the_settle_rolls_back(error: Exception) -> None:
    conn = ScriptedConn(error=error)
    with pytest.raises(type(error)):
        mirror_hold(_conn(conn), _ctx(ActionType.HOLD_INVOICE))


# --- the settle path: the mirror shares the action's transaction and lands in the audit ---


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {"moves": [], "appended": []}
    monkeypatch.setattr(worker, "finish", lambda *a, **k: None)
    monkeypatch.setattr(
        worker, "move_action", lambda conn, aid, src, dst: calls["moves"].append(dst)
    )
    monkeypatch.setattr(
        worker, "append", lambda conn, aid, payload, now=None: calls["appended"].append(payload)
    )
    monkeypatch.setattr(worker, "_of_action", lambda conn, aid: None)
    return calls


def _row() -> OutboxRow:
    return OutboxRow(id=7, action_id="act.ct.mirror1", step="block")


def _settle(conn: ScriptedConn, ctx: ActionContext, settlement: Settlement) -> None:
    worker._settle(
        _conn(conn),
        _row(),
        ctx,
        settlement,
        datetime.now(UTC),
        False,
        None,
    )


def test_a_settled_hold_sets_on_hold_in_the_same_transaction_as_the_audit(
    captured: dict[str, Any],
) -> None:
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    _settle(conn, _ctx(ActionType.HOLD_INVOICE), Settlement("sent", "written", 200))
    assert captured["moves"] == [State.EXECUTED]
    assert len(conn.statements) == 1
    assert captured["appended"][0]["ont_invoice_hold"] == {"status": "updated", "on_hold": True}


def test_a_failed_action_writes_no_invoice_hold(captured: dict[str, Any]) -> None:
    conn = ScriptedConn(rows=[("inv.bpi.1",)])
    _settle(conn, _ctx(ActionType.RELEASE_INVOICE), Settlement("failed", "refused", 417))
    assert captured["moves"] == [State.FAILED]
    assert conn.statements == []
    assert "ont_invoice_hold" not in captured["appended"][0]


def test_a_refused_mirror_still_lets_the_action_and_its_audit_commit(
    captured: dict[str, Any],
) -> None:
    conn = ScriptedConn(error=_refusal())
    _settle(conn, _ctx(ActionType.HOLD_INVOICE), Settlement("sent", "written", 200))
    assert captured["moves"] == [State.EXECUTED]
    assert captured["appended"][0]["ont_invoice_hold"]["status"] == "refused"


def test_a_lock_timeout_in_the_mirror_fails_the_settle_and_writes_no_audit(
    captured: dict[str, Any],
) -> None:
    conn = ScriptedConn(error=psycopg.errors.LockNotAvailable("lock timeout"))
    with pytest.raises(psycopg.errors.LockNotAvailable):
        _settle(conn, _ctx(ActionType.HOLD_INVOICE), Settlement("sent", "written", 200))
    assert captured["appended"] == []


def test_the_worker_pass_survives_a_failed_settle_and_leaves_the_row_for_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # run_once logs the failure and goes on. The settle transaction rolled back, so the outbox row
    # is still pending under its lease; the next claim (prior > 0) looks the effect up in ERPNext
    # and settles it then (the live round trip is in test_hold_mirror_live.py).
    claims = [_row(), None]
    settled: list[str] = []
    monkeypatch.setattr(worker, "claim_next", lambda *a, **k: claims.pop(0))
    monkeypatch.setattr(worker, "_handle", lambda *a, **k: _raise_lock())
    monkeypatch.setattr(worker, "finish", lambda *a, **k: settled.append("finish"))
    handled = worker.run_once(_conn(ScriptedConn()), object(), {}, sleep=lambda _s: None)  # type: ignore[arg-type]
    assert handled == 1
    assert settled == []


def _raise_lock() -> None:
    raise psycopg.errors.LockNotAvailable("lock timeout")


def test_an_action_without_a_mirror_keeps_its_audit_payload_unchanged() -> None:
    settlement = Settlement("sent", "written", 200)
    plain = audit_for(
        _ctx(ActionType.APPROVE_PO),
        settlement,
        step="approve",
        ai_assisted=False,
        exception_id=None,
    )
    assert "ont_invoice_hold" not in plain
    assert plain == audit_for(
        _ctx(ActionType.APPROVE_PO),
        settlement,
        step="approve",
        ai_assisted=False,
        exception_id=None,
        mirror=None,
    )


# --- a settle that never succeeds: the mirror is given up after MAX_ATTEMPTS claims -------------
#
# A database error in the mirror that does not clear (a revoked grant, a constraint outside class
# 23) used to roll the settle back on every claim, forever: the action stayed ACCEPTED with no audit
# record while ERPNext already held the invoice. Once the attempts are used up, the worker settles
# the action without the ont.invoice write and records the error in the audit payload instead, so
# reconcile_holds can bring ont into step later.


def _hold_row(attempts: int, action_type: ActionType = ActionType.HOLD_INVOICE) -> OutboxRow:
    return OutboxRow(
        id=7,
        action_id="act.ct.mirror1",
        step="block",
        payload={
            "action_type": action_type.value,
            "target": "ACC-PINV-2026-00224",
            "on_behalf_of": "ana.clerk",
            "reason": "duplicate check",
            "modified": "m1",
        },
        attempts=attempts,
    )


def _handle(
    monkeypatch: pytest.MonkeyPatch,
    conn: ScriptedConn,
    row: OutboxRow,
    settlement: Settlement,
) -> None:
    monkeypatch.setattr(worker, "run_row", lambda *a, **k: settlement)
    action_type = ActionType(str(row.payload["action_type"]))
    worker._handle(
        _conn(conn),
        cast(Any, object()),
        cast(Any, {action_type: object()}),
        row,
        datetime.now(UTC),
        lambda _s: None,
    )


def test_a_mirror_error_is_raised_while_claims_remain_so_the_row_is_retried(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_actions.retry import MAX_ATTEMPTS

    conn = ScriptedConn(error=psycopg.errors.InsufficientPrivilege("no grant"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _handle(monkeypatch, conn, _hold_row(MAX_ATTEMPTS - 2), Settlement("done", "CONFIRMED"))
    assert captured["appended"] == []


def test_a_mirror_error_on_the_last_claim_settles_the_action_and_records_the_error(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_actions.retry import MAX_ATTEMPTS

    conn = ScriptedConn(error=psycopg.errors.InsufficientPrivilege("no grant"))
    _handle(monkeypatch, conn, _hold_row(MAX_ATTEMPTS - 1), Settlement("done", "CONFIRMED"))
    # the first settle tried the mirror and rolled back; the second one did not try it again
    assert len(conn.statements) == 1
    assert captured["moves"] == [State.EXECUTED, State.EXECUTED]
    assert len(captured["appended"]) == 1
    assert captured["appended"][0]["ont_invoice_hold"] == {
        "status": "error",
        "on_hold": True,
        "sqlstate": "42501",
        "error": "InsufficientPrivilege",
    }


def test_a_release_mirror_error_on_the_last_claim_records_on_hold_false(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_actions.retry import MAX_ATTEMPTS

    conn = ScriptedConn(error=psycopg.errors.UndefinedColumn("gone"))
    row = _hold_row(MAX_ATTEMPTS - 1, ActionType.RELEASE_INVOICE)
    _handle(monkeypatch, conn, row, Settlement("sent", "OK", 200))
    mirror = captured["appended"][0]["ont_invoice_hold"]
    assert mirror["status"] == "error"
    assert mirror["on_hold"] is False


def test_a_settle_error_outside_a_hold_or_release_is_still_raised_on_the_last_claim(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the mirror can be given up: an action with no mirror has nothing to leave out.
    from ct_actions.retry import MAX_ATTEMPTS

    def refused_finish(*args: object, **kwargs: object) -> None:
        raise psycopg.errors.InsufficientPrivilege("no grant")

    monkeypatch.setattr(worker, "finish", refused_finish)
    row = _hold_row(MAX_ATTEMPTS - 1, ActionType.APPROVE_PO)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _handle(monkeypatch, ScriptedConn(), row, Settlement("sent", "OK", 200))
    assert captured["appended"] == []


def test_a_failed_settlement_that_cannot_be_written_is_still_raised_on_the_last_claim(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_actions.retry import MAX_ATTEMPTS

    def refused_append(*args: object, **kwargs: object) -> None:
        raise psycopg.errors.InsufficientPrivilege("no grant")

    monkeypatch.setattr(worker, "append", refused_append)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _handle(
            monkeypatch,
            ScriptedConn(),
            _hold_row(MAX_ATTEMPTS - 1),
            Settlement("failed", "ERP_REFUSED", 417),
        )
