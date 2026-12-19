"""Retry policy of the ERPNext client (PHASE_5_PLAN A7 and A8, DESIGN section 7 step 6)."""

from datetime import UTC, datetime, timedelta

import pytest

from ct_actions.retry import (
    MAX_ATTEMPTS,
    Attempt,
    RunResult,
    Step,
    delay_seconds,
    drive,
    next_at,
    next_step,
)

# --- the policy constants ----------------------------------------------------------------------


def test_cap_is_five_attempts() -> None:
    assert MAX_ATTEMPTS == 5


# --- backoff schedule --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failed_attempt", "seconds"),
    [(1, 1.0), (2, 2.0), (3, 4.0), (4, 8.0), (5, 16.0)],
)
def test_backoff_is_exponential_from_one_second(failed_attempt: int, seconds: float) -> None:
    assert delay_seconds(failed_attempt) == seconds


def test_backoff_is_capped_for_very_late_attempts() -> None:
    assert delay_seconds(7) == 30.0
    assert delay_seconds(10_000) == 30.0


def test_backoff_refuses_attempt_zero() -> None:
    with pytest.raises(ValueError, match="attempt"):
        delay_seconds(0)


def test_next_at_adds_the_delay_to_the_injected_now() -> None:
    now = datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC)
    assert next_at(now, 3) == now + timedelta(seconds=4)


def test_next_at_refuses_a_naive_clock() -> None:
    with pytest.raises(ValueError, match="naive"):
        next_at(datetime(2026, 12, 19, 9, 0, 0), 1)


# --- the pure decision -------------------------------------------------------------------------


@pytest.mark.parametrize(("attempt", "status"), [(1, 200), (1, 201), (1, 204), (3, 200)])
def test_success_is_done(attempt: int, status: int) -> None:
    assert next_step(attempt, status, False) is Step.DONE


@pytest.mark.parametrize("attempt", [1, 2, 3, 4])
def test_429_is_looked_up_then_retried_while_attempts_remain(attempt: int) -> None:
    assert next_step(attempt, 429, False) is Step.LOOKUP_THEN_RETRY


def test_429_on_the_last_attempt_is_looked_up_then_fails() -> None:
    assert next_step(5, 429, False) is Step.LOOKUP_THEN_FAIL


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_is_unknown_so_look_up_then_retry(status: int) -> None:
    assert next_step(1, status, False) is Step.LOOKUP_THEN_RETRY


def test_5xx_on_the_last_attempt_is_looked_up_then_fails() -> None:
    assert next_step(5, 500, False) is Step.LOOKUP_THEN_FAIL


@pytest.mark.parametrize("attempt", [1, 2, 3, 4])
def test_timeout_is_unknown_so_look_up_then_retry(attempt: int) -> None:
    assert next_step(attempt, None, True) is Step.LOOKUP_THEN_RETRY


def test_timeout_on_the_last_attempt_is_looked_up_then_fails() -> None:
    assert next_step(5, None, True) is Step.LOOKUP_THEN_FAIL


def test_transport_error_without_status_is_unknown_too() -> None:
    assert next_step(1, None, False) is Step.LOOKUP_THEN_RETRY
    assert next_step(5, None, False) is Step.LOOKUP_THEN_FAIL


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_other_4xx_never_retry(status: int) -> None:
    assert next_step(1, status, False) is Step.FAIL


def test_a_4xx_on_the_first_attempt_fails_fast() -> None:
    assert next_step(1, 417, False) is Step.FAIL


@pytest.mark.parametrize("attempt", [2, 4])
def test_a_4xx_from_a_later_attempt_is_looked_up_before_it_is_recorded_failed(
    attempt: int,
) -> None:
    # A later call refused: the first call may have been applied, so ERPNext is checked first.
    assert next_step(attempt, 417, False) is Step.LOOKUP_THEN_FAIL


def test_redirect_is_not_a_success_and_is_not_retried() -> None:
    assert next_step(1, 302, False) is Step.FAIL


@pytest.mark.parametrize(
    ("attempt", "status", "timed_out"),
    [(0, 500, False), (6, 500, False), (1, 99, False), (1, 600, False)],
)
def test_out_of_range_inputs_are_refused(attempt: int, status: int, timed_out: bool) -> None:
    with pytest.raises(ValueError):
        next_step(attempt, status, timed_out)


def test_a_timeout_cannot_also_carry_a_status() -> None:
    with pytest.raises(ValueError, match="timed_out"):
        next_step(1, 500, True)


def test_attempt_is_a_frozen_record() -> None:
    attempt = Attempt(status=503)
    assert attempt.timed_out is False
    with pytest.raises(AttributeError):
        attempt.status = 200  # type: ignore[misc]


# --- the driver with an injected sleep ---------------------------------------------------------


class _Script:
    """Replays a fixed list of outcomes and records every call."""

    def __init__(self, outcomes: list[Attempt]) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    def __call__(self) -> Attempt:
        self.calls += 1
        return self._outcomes.pop(0)


def _no_lookup() -> bool:
    raise AssertionError("lookup must not run here")


def _never_found() -> bool:
    return False


def test_first_attempt_success_sleeps_nothing() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=201)])
    result = drive(script, found=_no_lookup, sleep=sleeps.append)
    assert result == RunResult(done=True, attempts=1, last_step=Step.DONE)
    assert sleeps == []
    assert script.calls == 1


def test_429_then_success_sleeps_once_for_the_first_backoff() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=429), Attempt(status=200)])
    result = drive(script, found=_never_found, sleep=sleeps.append)
    assert result.done is True
    assert result.attempts == 2
    assert sleeps == [1.0]


def test_five_server_errors_in_a_row_give_up_after_four_sleeps() -> None:
    sleeps: list[float] = []
    lookups: list[int] = []

    def not_found() -> bool:
        lookups.append(1)
        return False

    script = _Script([Attempt(status=500)] * 5)
    result = drive(script, found=not_found, sleep=sleeps.append)
    assert result == RunResult(done=False, attempts=5, last_step=Step.LOOKUP_THEN_FAIL)
    assert sleeps == [1.0, 2.0, 4.0, 8.0]
    assert len(lookups) == 5  # before each of the four retries, and once before FAILED


def test_a_client_error_fails_at_once() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=422)])
    result = drive(script, found=_no_lookup, sleep=sleeps.append)
    assert result == RunResult(done=False, attempts=1, last_step=Step.FAIL)
    assert sleeps == []


def test_timeout_where_lookup_finds_the_action_counts_as_done_without_a_resend() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=None, timed_out=True)])
    result = drive(script, found=lambda: True, sleep=sleeps.append)
    assert result == RunResult(done=True, attempts=1, last_step=Step.LOOKUP_THEN_RETRY)
    assert sleeps == []
    assert script.calls == 1


def test_timeout_where_lookup_finds_nothing_retries_after_backoff() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=None, timed_out=True), Attempt(status=200)])
    result = drive(script, found=lambda: False, sleep=sleeps.append)
    assert result.done is True
    assert result.attempts == 2
    assert sleeps == [1.0]


def test_the_lookup_runs_before_every_retry_whatever_the_error_class() -> None:
    lookups: list[int] = []

    def found() -> bool:
        lookups.append(1)
        return False

    script = _Script([Attempt(status=429), Attempt(status=200)])
    drive(script, found=found, sleep=lambda _: None)
    assert lookups == [1]


def test_a_429_whose_lookup_finds_the_effect_is_done_without_a_resend() -> None:
    sleeps: list[float] = []
    script = _Script([Attempt(status=429)])
    result = drive(script, found=lambda: True, sleep=sleeps.append)
    assert result == RunResult(done=True, attempts=1, last_step=Step.LOOKUP_THEN_RETRY)
    assert script.calls == 1
    assert sleeps == []


def test_a_later_4xx_whose_lookup_finds_the_effect_counts_as_done() -> None:
    answers = iter([False, True])
    script = _Script([Attempt(status=503), Attempt(status=422)])
    result = drive(script, found=lambda: next(answers), sleep=lambda _: None)
    assert result == RunResult(done=True, attempts=2, last_step=Step.LOOKUP_THEN_FAIL)
    assert script.calls == 2


def test_a_later_4xx_not_found_is_recorded_failed_after_the_lookup() -> None:
    lookups: list[int] = []

    def not_found() -> bool:
        lookups.append(1)
        return False

    script = _Script([Attempt(status=503), Attempt(status=422)])
    result = drive(script, found=not_found, sleep=lambda _: None)
    assert result == RunResult(done=False, attempts=2, last_step=Step.LOOKUP_THEN_FAIL)
    assert len(lookups) == 2
