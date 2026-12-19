"""The worker's per-row decision (PHASE_5_PLAN A7, A8; gate G5.2, G5.6), with a scripted ERPNext.

`run_row` is pure: no database, and sleeps are recorded instead of taken. The database side of a
row (claim, settle) is tested in test_outbox.py and test_service_db.py.
"""

from __future__ import annotations

import pytest
from doubles import FakeErp, FakeSpec

from ct_actions.authority import ActionType
from ct_actions.ports import (
    ActionContext,
    ErpError,
    ErpRefused,
    ErpTimeout,
    ErpTransient,
    PreCheck,
)
from ct_actions.retry import MAX_ATTEMPTS
from ct_actions.worker import Settlement, run_row, unexpected_settlement


def ctx() -> ActionContext:
    return ActionContext(
        action_id="act.ct.row-1",
        action_type=ActionType.HOLD_INVOICE,
        target="PINV-ROW",
        on_behalf_of="ana.clerk",
        params={"hold_comment": "duplicate check"},
        reason="duplicate check",
        scenario_ts="2026-12-19",
    )


def run(
    spec: FakeSpec,
    *,
    locked: str | None = "m1",
    prior: int = 0,
    claims: int = 1,
) -> tuple[Settlement, list[float]]:
    sleeps: list[float] = []
    result = run_row(
        spec,
        FakeErp(),
        ctx(),
        locked=locked,
        prior=prior,
        claims=claims,
        sleep=sleeps.append,
    )
    return result, sleeps


def test_a_clean_first_attempt_is_sent_and_records_before_and_after() -> None:
    spec = FakeSpec()
    result, sleeps = run(spec)
    assert result.kind == "sent"
    assert result.response_code == 200
    assert result.before == {"on_hold": 0, "hold_comment": ""}
    assert result.after == {"on_hold": 1}
    assert spec.calls == ["precheck", "execute"]
    assert sleeps == []


def test_a_retry_that_finds_the_effect_counts_as_done_and_writes_nothing() -> None:
    spec = FakeSpec(lookups=[True])
    result, _ = run(spec, prior=1)
    assert result.kind == "done"
    assert spec.calls == ["lookup"]


def test_a_lost_response_found_by_lookup_is_not_sent_twice() -> None:
    spec = FakeSpec(executions=[ErpTimeout("ERP_TIMEOUT")], lookups=[True])
    result, sleeps = run(spec)
    assert result.kind == "done"
    assert spec.calls == ["precheck", "execute", "lookup"]
    assert spec.calls.count("execute") == 1
    assert sleeps == []


def test_a_timeout_not_found_is_retried_after_one_second() -> None:
    spec = FakeSpec(
        executions=[ErpTimeout("ERP_TIMEOUT"), {"after": {"on_hold": 1}}],
        lookups=[False],
    )
    result, sleeps = run(spec)
    assert result.kind == "sent"
    assert spec.calls == ["precheck", "execute", "lookup", "execute"]
    assert sleeps == [1.0]


def test_a_2xx_the_client_cannot_read_is_unknown_and_looked_up_never_sent_as_success() -> None:
    # ErpError("bad_response") with status 200: the write may have landed, so not a success.
    spec = FakeSpec(executions=[ErpError("bad_response", 200)], lookups=[True])
    result, _ = run(spec)
    assert result.kind == "done"
    assert spec.calls.count("execute") == 1


def test_a_lookup_that_raises_counts_as_not_found() -> None:
    spec = FakeSpec(lookups=[ErpTimeout("ERP_TIMEOUT")])
    result, _ = run(spec, prior=1)
    assert result.kind == "sent"
    assert spec.calls == ["lookup", "precheck", "execute"]


def test_rate_limits_look_up_before_each_retry_and_fail_after_five_attempts() -> None:
    spec = FakeSpec(executions=[ErpTransient("ERP_RATE_LIMITED", 429)] * MAX_ATTEMPTS)
    result, sleeps = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ERP_RATE_LIMITED"
    assert result.response_code == 429
    assert spec.calls.count("execute") == MAX_ATTEMPTS
    assert spec.calls.count("lookup") == MAX_ATTEMPTS
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


def test_server_errors_look_up_before_each_retry_and_once_more_before_failing() -> None:
    spec = FakeSpec(executions=[ErpTransient("ERP_UNAVAILABLE", 503)] * MAX_ATTEMPTS)
    result, sleeps = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ERP_UNAVAILABLE"
    assert spec.calls.count("execute") == MAX_ATTEMPTS
    assert spec.calls.count("lookup") == MAX_ATTEMPTS  # four inside the loop, one final
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


def test_a_final_lookup_that_finds_the_effect_turns_the_failure_into_done() -> None:
    spec = FakeSpec(
        executions=[ErpTransient("ERP_UNAVAILABLE", 503)] * MAX_ATTEMPTS,
        lookups=[False, False, False, False, True],
    )
    result, _ = run(spec)
    assert result.kind == "done"


def test_a_client_error_fails_fast_with_no_lookup_and_no_sleep() -> None:
    spec = FakeSpec(executions=[ErpRefused("ERP_REFUSED", 422)])
    result, sleeps = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ERP_REFUSED"
    assert result.response_code == 422
    assert spec.calls == ["precheck", "execute"]
    assert sleeps == []


def test_a_document_changed_since_the_lock_fails_as_stale_and_nothing_is_written() -> None:
    spec = FakeSpec(precheck_result=PreCheck(ok=True, reason_code="OK", modified="m2"))
    result, _ = run(spec, locked="m1")
    assert result.kind == "failed"
    assert result.reason == "STALE"
    assert spec.calls == ["precheck"]


def test_a_failed_pre_check_on_execution_fails_with_its_code() -> None:
    spec = FakeSpec(precheck_result=PreCheck(ok=False, reason_code="ALREADY_HELD"))
    result, _ = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ALREADY_HELD"
    assert "execute" not in spec.calls


def test_a_row_with_no_lock_is_failed_without_touching_erp() -> None:
    spec = FakeSpec()
    result, _ = run(spec, locked=None)
    assert result.reason == "NO_LOCK"
    assert spec.calls == []


def test_an_unreadable_erp_is_retried_later_until_the_attempts_run_out() -> None:
    result, _ = run(FakeSpec(precheck_error=ErpError("ERP_NO_RESPONSE")), claims=1)
    assert result.kind == "later"
    assert result.retry_after_s == 1.0
    last, _ = run(FakeSpec(precheck_error=ErpError("ERP_NO_RESPONSE")), claims=MAX_ATTEMPTS)
    assert last.kind == "failed"
    assert last.reason == "ERP_UNAVAILABLE"


# --- C1: a later call that is refused never re-sends the primary call ----------------------------


def test_a_refused_later_call_is_looked_up_and_a_found_effect_is_success_not_failure() -> None:
    spec = FakeSpec(
        executions=[ErpTransient("ERP_UNAVAILABLE", 503), ErpRefused("ERP_REFUSED", 422)],
        lookups=[False, True],
    )
    result, sleeps = run(spec)
    assert result.kind == "done"
    assert result.reason == "CONFIRMED"
    assert spec.calls == ["precheck", "execute", "lookup", "execute", "lookup"]
    assert sleeps == [1.0]


def test_a_refused_later_call_not_found_is_failed_only_after_the_lookup() -> None:
    spec = FakeSpec(
        executions=[ErpTransient("ERP_UNAVAILABLE", 503), ErpRefused("ERP_REFUSED", 422)],
        lookups=[False, False],
    )
    result, _ = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ERP_REFUSED"
    assert result.response_code == 422
    assert spec.calls == ["precheck", "execute", "lookup", "execute", "lookup"]


def test_a_secondary_failure_is_recorded_on_the_settlement_and_not_retried() -> None:
    summary = {"after": {"assigned": False}, "secondary_failed": "ToDo"}
    spec = FakeSpec(executions=[summary])
    result, sleeps = run(spec)
    assert result.kind == "sent"
    assert result.secondary_failed == "ToDo"
    assert spec.calls == ["precheck", "execute"]
    assert sleeps == []


def test_a_lookup_confirmed_settlement_names_the_secondary_step_still_missing() -> None:
    spec = FakeSpec(lookups=[True], gap="ToDo")
    result, _ = run(spec, prior=1)
    assert result.kind == "done"
    assert result.secondary_failed == "ToDo"
    assert spec.calls == ["lookup"]


def test_an_audit_payload_names_the_secondary_step_that_failed() -> None:
    from ct_actions.worker import audit_for

    action_ctx = ctx()
    sent = audit_for(
        action_ctx,
        Settlement("sent", "OK", 200, secondary_failed="ToDo"),
        step="supplier_query",
        ai_assisted=False,
        exception_id=None,
    )
    assert sent["kind"] == "erpnext_write"
    assert sent["secondary_failed"] == "ToDo"
    confirmed = audit_for(
        action_ctx,
        Settlement("done", "CONFIRMED", secondary_failed="Comment"),
        step="hold_invoice",
        ai_assisted=False,
        exception_id=None,
    )
    assert confirmed["kind"] == "confirmed_by_lookup"
    assert confirmed["secondary_failed"] == "Comment"
    clean = audit_for(
        action_ctx,
        Settlement("done", "CONFIRMED"),
        step="hold_invoice",
        ai_assisted=False,
        exception_id=None,
    )
    assert "secondary_failed" not in clean


# --- C3: a row that raises outside the ERPNext classes is retried, then failed INTERNAL ----------


def test_an_unexpected_exception_is_retried_later_with_a_fixed_reason() -> None:
    settlement = unexpected_settlement(1)
    assert settlement.kind == "later"
    assert settlement.reason == "INTERNAL"
    assert settlement.retry_after_s == 1.0


def test_an_unexpected_exception_fails_with_internal_once_the_attempts_are_used() -> None:
    settlement = unexpected_settlement(MAX_ATTEMPTS)
    assert settlement.kind == "failed"
    assert settlement.reason == "INTERNAL"


# --- C3: one bad row never stops the pass; main logs the class name and goes on -----------------


def test_run_once_keeps_going_after_a_row_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from ct_actions import worker
    from ct_actions.outbox import OutboxRow
    from ct_actions.service import Registry

    rows = [
        OutboxRow(id=1, action_id="act.ct.a", step="hold_invoice", payload={}),
        OutboxRow(id=2, action_id="act.ct.b", step="hold_invoice", payload={}),
    ]
    handled_ids: list[int] = []

    def claim(conn: object, **kwargs: object) -> OutboxRow | None:
        return rows.pop(0) if rows else None

    def handle(
        conn: object, erp: object, registry: Registry, row: OutboxRow, *args: object
    ) -> None:
        handled_ids.append(row.id)
        if row.id == 1:
            raise RuntimeError("a row-level failure")

    monkeypatch.setattr(worker, "claim_next", claim)
    monkeypatch.setattr(worker, "_handle", handle)
    handled = worker.run_once(None, FakeErp(), {}, limit=5)  # type: ignore[arg-type]
    assert handled == 2
    assert handled_ids == [1, 2]


def test_main_once_survives_a_failed_pass_and_logs_only_the_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ct_actions import worker
    from ct_actions.config import Settings

    class _Conn:
        def close(self) -> None:
            pass

    class _Erp:
        def __init__(self, *args: object) -> None:
            pass

        def __enter__(self) -> _Erp:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

    def failing_pass(*args: object, **kwargs: object) -> int:
        raise RuntimeError("SELECT secret FROM ops.outbox sentinel-pass-text")

    monkeypatch.setattr(worker.Settings, "from_env", classmethod(lambda cls: Settings()))
    monkeypatch.setattr(worker, "connect_actions", lambda settings: _Conn())
    monkeypatch.setattr(worker, "ErpClient", _Erp)
    monkeypatch.setattr(worker, "run_once", failing_pass)
    caplog.set_level("INFO")
    assert worker.main(["--once"]) == 1
    assert "RuntimeError" in caplog.text
    assert "sentinel-pass-text" not in caplog.text
    assert "SELECT secret" not in caplog.text
