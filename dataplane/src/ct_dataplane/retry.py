"""Retry with jittered exponential backoff (Phase 1, task 1.3).

Full jitter: the delay before retry n is uniform in [0, min(cap, base * 2**n)]. The random
source and the sleep function are injected, so tests and reruns are deterministic (rule 5).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable


def backoff_delay(attempt: int, *, base: float, cap: float, rng: random.Random) -> float:
    """Seconds to wait after failed attempt `attempt` (0-based), with full jitter."""
    ceiling = min(cap, base * (2**attempt))
    return rng.uniform(0.0, ceiling)


def retry_call[T](
    fn: Callable[[], T],
    *,
    attempts: int,
    base: float,
    cap: float,
    rng: random.Random,
    sleep: Callable[[float], object] = time.sleep,
    retryable: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Call fn up to `attempts` times. Re-raise the last error when every attempt fails.

    Errors outside `retryable` are raised at once, because retrying a bad input never helps.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    for attempt in range(attempts - 1):
        try:
            return fn()
        except retryable:
            sleep(backoff_delay(attempt, base=base, cap=cap, rng=rng))
    # The last attempt runs outside the try, so its error propagates to the caller.
    return fn()
