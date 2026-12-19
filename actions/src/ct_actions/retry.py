"""Retry policy for ERPNext calls (PHASE_5_PLAN A7 and A8).

- At most MAX_ATTEMPTS attempts. Backoff after failed attempt n is 1, 2, 4, 8 seconds (capped).
- 2xx: done.
- 429: the request was refused, so nothing was applied: retry.
- 5xx, a timeout, or a transport error without a status: the outcome is unknown. Look the
  action up in ERPNext first; an existing match counts as success, otherwise retry.
- Any other 4xx, and any other status: fail fast, never retry.

`next_step` is the pure decision. `drive` runs it with an injected sleep, so tests need no
waiting and the worker (5.5) can reuse the same loop.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

MAX_ATTEMPTS: Final = 5
BASE_DELAY_S: Final = 1.0
BACKOFF_FACTOR: Final = 2.0
MAX_DELAY_S: Final = 30.0
_MAX_EXPONENT: Final = 32  # keeps the power finite for any attempt number


class Step(StrEnum):
    DONE = "DONE"
    RETRY = "RETRY"
    LOOKUP_THEN_RETRY = "LOOKUP_THEN_RETRY"
    FAIL = "FAIL"


@dataclass(frozen=True)
class Attempt:
    """The outcome of one call: an HTTP status, or a timeout (status None)."""

    status: int | None
    timed_out: bool = False


@dataclass(frozen=True)
class RunResult:
    done: bool
    attempts: int
    last_step: Step


def delay_seconds(failed_attempt: int) -> float:
    """Seconds to wait after attempt `failed_attempt` (1-based) failed."""
    if failed_attempt < 1:
        raise ValueError("attempt numbers start at 1")
    exponent = min(failed_attempt - 1, _MAX_EXPONENT)
    return min(MAX_DELAY_S, BASE_DELAY_S * BACKOFF_FACTOR**exponent)


def next_at(now: datetime, failed_attempt: int) -> datetime:
    """When the next attempt may run, from an injected clock reading `now`."""
    if now.utcoffset() is None:
        raise ValueError("naive clock reading")
    return now + timedelta(seconds=delay_seconds(failed_attempt))


def next_step(attempt: int, status: int | None, timed_out: bool) -> Step:
    """Decide what to do after attempt `attempt` (1-based) returned `status` or timed out."""
    if not 1 <= attempt <= MAX_ATTEMPTS:
        raise ValueError("attempt outside 1..MAX_ATTEMPTS")
    if timed_out:
        if status is not None:
            raise ValueError("timed_out attempt cannot carry a status")
        return _unknown(attempt)
    if status is None:
        return _unknown(attempt)  # transport error: the request may have reached ERPNext
    if not 100 <= status <= 599:
        raise ValueError("HTTP status outside 100..599")
    if 200 <= status <= 299:
        return Step.DONE
    if status == 429:
        return Step.RETRY if attempt < MAX_ATTEMPTS else Step.FAIL
    if status >= 500:
        return _unknown(attempt)
    return Step.FAIL


def _unknown(attempt: int) -> Step:
    return Step.LOOKUP_THEN_RETRY if attempt < MAX_ATTEMPTS else Step.FAIL


def drive(
    call: Callable[[], Attempt],
    *,
    found: Callable[[], bool],
    sleep: Callable[[float], None],
) -> RunResult:
    """Run `call` under the policy. `found` is the ERPNext lookup for unknown outcomes."""
    attempt = 1
    while True:
        outcome = call()
        step = next_step(attempt, outcome.status, outcome.timed_out)
        if step is Step.DONE:
            return RunResult(done=True, attempts=attempt, last_step=step)
        if step is Step.FAIL:
            return RunResult(done=False, attempts=attempt, last_step=step)
        if step is Step.LOOKUP_THEN_RETRY and found():
            return RunResult(done=True, attempts=attempt, last_step=step)
        sleep(delay_seconds(attempt))
        attempt += 1
