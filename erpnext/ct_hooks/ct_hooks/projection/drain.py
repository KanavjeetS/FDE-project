"""Drain of the Repost Item Valuation queue (task 3.20, spec section 9.1, drain.py).

Run inside the backend container, by snapshot.sh before the backup:
    bench --site <site> execute ct_hooks.projection.drain.run --kwargs '{"timeout_s": 1800}'

Loop: pending is the number of submitted Repost Item Valuation documents with status Queued or In
Progress. Zero returns {pending: 0, rounds}. Otherwise repost_entries() runs, the work is committed,
and the loop goes on. Past timeout_s the run raises DrainError, whose message carries the pending
count and nothing else.

repost_entries() returns without work when Stock Reposting Settings enables parallel reposting or
when the current time is outside a configured reposting timeslot. The loop cannot tell those cases
apart from a stuck queue, so both end in DrainError at the timeout.
"""

from __future__ import annotations

import importlib
import time
from collections.abc import Callable
from typing import Any, Final, Protocol

REPOST_MODULE: Final[str] = "erpnext.stock.doctype.repost_item_valuation.repost_item_valuation"
DOCTYPE: Final[str] = "Repost Item Valuation"
TIMEOUT_S: Final[float] = 1800.0
POLL_S: Final[float] = 5.0


class DrainError(RuntimeError):
    """The repost queue still holds work at the timeout. The message carries the count only."""

    def __init__(self, pending: int) -> None:
        super().__init__(f"repost queue not drained: {pending} pending")
        self.pending = pending


class Gateway(Protocol):
    """The ERPNext calls of the drain. FrappeGateway is the real one."""

    def pending(self) -> int: ...
    def repost(self) -> None: ...
    def commit(self) -> None: ...


def _frappe() -> Any:
    return importlib.import_module("frappe")


class FrappeGateway:
    """The Gateway over frappe and ERPNext. Runs inside the backend container only."""

    def pending(self) -> int:
        queued = {"docstatus": 1, "status": ["in", ["Queued", "In Progress"]]}
        return int(_frappe().db.count(DOCTYPE, queued))

    def repost(self) -> None:
        importlib.import_module(REPOST_MODULE).repost_entries()

    def commit(self) -> None:
        _frappe().db.commit()


def run(
    timeout_s: float = TIMEOUT_S,
    *,
    gateway: Gateway | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    poll_s: float = POLL_S,
) -> dict[str, int]:
    """Repost until the queue is empty. Returns {pending, rounds}; DrainError at timeout."""
    active: Gateway = gateway if gateway is not None else FrappeGateway()
    started = clock()
    rounds = 0
    while True:
        pending = active.pending()
        if pending == 0:
            return {"pending": 0, "rounds": rounds}
        if clock() - started >= timeout_s:
            raise DrainError(pending)
        active.repost()
        active.commit()
        rounds += 1
        sleep(poll_s)
