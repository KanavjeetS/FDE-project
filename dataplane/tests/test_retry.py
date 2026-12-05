"""Tests for retry with jittered backoff (Phase 1, task 1.3).

Connectors call remote systems (S3, REST, databases). A transient failure is retried with full
jitter; the random source and the sleep function are injected so the tests are deterministic.
"""

from __future__ import annotations

import random

import pytest

from ct_dataplane.retry import backoff_delay, retry_call


def test_backoff_delay_stays_within_the_exponential_cap() -> None:
    rng = random.Random(7)
    for attempt in range(12):
        delay = backoff_delay(attempt, base=0.5, cap=10.0, rng=rng)
        assert 0.0 <= delay <= min(10.0, 0.5 * 2**attempt)


def test_backoff_delay_is_reproducible_for_a_seed() -> None:
    first = [backoff_delay(a, base=0.5, cap=10.0, rng=random.Random(42)) for a in range(5)]
    second = [backoff_delay(a, base=0.5, cap=10.0, rng=random.Random(42)) for a in range(5)]
    assert first == second


def test_the_first_success_is_returned_without_sleeping() -> None:
    sleeps: list[float] = []
    result = retry_call(
        lambda: "ok", attempts=3, base=0.1, cap=1.0, rng=random.Random(1), sleep=sleeps.append
    )
    assert result == "ok"
    assert sleeps == []


def test_transient_failures_are_retried_until_success() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("connection reset")
        return "ok"

    result = retry_call(
        flaky,
        attempts=3,
        base=0.1,
        cap=1.0,
        rng=random.Random(1),
        sleep=sleeps.append,
        retryable=(OSError,),
    )
    assert result == "ok"
    assert calls["n"] == 3
    assert len(sleeps) == 2


def test_the_last_error_is_raised_after_the_final_attempt() -> None:
    calls = {"n": 0}
    sleeps: list[float] = []

    def broken() -> None:
        calls["n"] += 1
        raise ValueError(f"failure {calls['n']}")

    with pytest.raises(ValueError, match="failure 3"):
        retry_call(
            broken,
            attempts=3,
            base=0.1,
            cap=1.0,
            rng=random.Random(1),
            sleep=sleeps.append,
            retryable=(ValueError,),
        )
    assert calls["n"] == 3
    assert len(sleeps) == 2


def test_errors_that_are_not_retryable_are_raised_at_once() -> None:
    calls = {"n": 0}

    def wrong_input() -> None:
        calls["n"] += 1
        raise KeyError("missing column")

    with pytest.raises(KeyError):
        retry_call(
            wrong_input,
            attempts=5,
            base=0.1,
            cap=1.0,
            rng=random.Random(1),
            sleep=lambda _s: None,
            retryable=(OSError,),
        )
    assert calls["n"] == 1


def test_at_least_one_attempt_is_required() -> None:
    with pytest.raises(ValueError, match="attempts"):
        retry_call(lambda: None, attempts=0, base=0.1, cap=1.0, rng=random.Random(1))
