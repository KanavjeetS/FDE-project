"""The worker's per-row decision (PHASE_5_PLAN A7, A8; gate G5.2, G5.6), with a scripted ERPNext.

`run_row` is pure: no database, and sleeps are recorded instead of taken. The database side of a
row (claim, settle) is tested in test_outbox.py and test_service_db.py.
"""

from __future__ import annotations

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
from ct_actions.worker import Settlement, run_row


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


def test_rate_limits_back_off_and_fail_after_five_attempts_without_a_lookup() -> None:
    spec = FakeSpec(executions=[ErpTransient("ERP_RATE_LIMITED", 429)] * MAX_ATTEMPTS)
    result, sleeps = run(spec)
    assert result.kind == "failed"
    assert result.reason == "ERP_RATE_LIMITED"
    assert result.response_code == 429
    assert spec.calls.count("execute") == MAX_ATTEMPTS
    assert "lookup" not in spec.calls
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
