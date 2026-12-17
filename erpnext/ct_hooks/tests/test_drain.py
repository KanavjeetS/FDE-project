"""Host tests for the Repost Item Valuation drain (task 3.20, spec section 9.1, drain.py).

The loop runs against an in-memory gateway and a fake clock, so the timeout is tested without
waiting. The frappe adapter is tested against fake frappe and erpnext modules. The drain runs
live inside the snapshot flow; these tests need no ERPNext.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection.drain import (  # noqa: E402
    REPOST_MODULE,
    DrainError,
    FrappeGateway,
    run,
)

QUEUE_FILTER = {"docstatus": 1, "status": ["in", ["Queued", "In Progress"]]}


class FakeClock:
    """A clock that only moves when the loop sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeGateway:
    """`per_round` documents leave the queue on each repost; zero means nothing ever drains."""

    def __init__(self, pending: int, per_round: int = 1) -> None:
        self.remaining = pending
        self.per_round = per_round
        self.reposts = 0
        self.commits = 0

    def pending(self) -> int:
        return self.remaining

    def repost(self) -> None:
        self.reposts += 1
        self.remaining = max(0, self.remaining - self.per_round)

    def commit(self) -> None:
        self.commits += 1


# -- the loop ----------------------------------------------------------------


def test_an_empty_queue_returns_at_once() -> None:
    gateway = FakeGateway(pending=0)
    clock = FakeClock()
    result = run(timeout_s=1800, gateway=gateway, clock=clock, sleep=clock.sleep)
    assert result == {"pending": 0, "rounds": 0}
    assert gateway.reposts == 0
    assert gateway.commits == 0
    assert clock.now == 0.0


def test_the_loop_reposts_and_commits_until_the_queue_is_empty() -> None:
    gateway = FakeGateway(pending=3, per_round=1)
    clock = FakeClock()
    result = run(timeout_s=1800, gateway=gateway, clock=clock, sleep=clock.sleep)
    assert result == {"pending": 0, "rounds": 3}
    assert gateway.reposts == 3
    assert gateway.commits == 3


def test_a_round_that_clears_the_queue_takes_fewer_rounds() -> None:
    gateway = FakeGateway(pending=5, per_round=2)
    clock = FakeClock()
    result = run(timeout_s=1800, gateway=gateway, clock=clock, sleep=clock.sleep)
    assert result == {"pending": 0, "rounds": 3}


def test_past_the_timeout_the_error_carries_only_the_pending_count() -> None:
    gateway = FakeGateway(pending=4, per_round=0)
    clock = FakeClock()
    with pytest.raises(DrainError) as caught:
        run(timeout_s=10, gateway=gateway, clock=clock, sleep=clock.sleep, poll_s=1)
    assert caught.value.pending == 4
    assert str(caught.value) == "repost queue not drained: 4 pending"
    assert clock.now == 10.0


def test_a_queue_emptied_at_the_deadline_still_returns_zero() -> None:
    gateway = FakeGateway(pending=1, per_round=1)
    clock = FakeClock()
    result = run(timeout_s=1, gateway=gateway, clock=clock, sleep=clock.sleep, poll_s=5)
    assert result == {"pending": 0, "rounds": 1}


# -- the frappe adapter (fake frappe and erpnext modules) --------------------


@pytest.fixture
def fake_frappe(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Registers fake frappe and erpnext modules; `calls` records every call, `state` the queue."""
    calls: list[tuple[str, Any]] = []
    state: dict[str, Any] = {"pending": 2}

    def count(doctype: str, filters: dict[str, Any]) -> int:
        calls.append(("count", (doctype, filters)))
        return int(state["pending"])

    def repost_entries() -> None:
        calls.append(("repost_entries", None))
        state["pending"] = 0

    def commit() -> None:
        calls.append(("commit", None))

    frappe = ModuleType("frappe")
    frappe.db = SimpleNamespace(count=count, commit=commit)  # type: ignore[attr-defined]
    repost_module = ModuleType(REPOST_MODULE)
    repost_module.repost_entries = repost_entries  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, REPOST_MODULE, repost_module)
    return {"calls": calls, "state": state}


def test_the_frappe_gateway_counts_the_queue_by_docstatus_and_status(
    fake_frappe: dict[str, Any],
) -> None:
    assert FrappeGateway().pending() == 2
    assert fake_frappe["calls"] == [("count", ("Repost Item Valuation", QUEUE_FILTER))]


def test_the_frappe_gateway_reposts_through_the_erpnext_function_and_commits(
    fake_frappe: dict[str, Any],
) -> None:
    gateway = FrappeGateway()
    gateway.repost()
    gateway.commit()
    assert fake_frappe["calls"] == [("repost_entries", None), ("commit", None)]
    assert fake_frappe["state"]["pending"] == 0


def test_run_without_a_gateway_uses_the_frappe_gateway(fake_frappe: dict[str, Any]) -> None:
    clock = FakeClock()
    result = run(timeout_s=1800, clock=clock, sleep=clock.sleep)
    assert result == {"pending": 0, "rounds": 1}
    names = [name for name, _ in fake_frappe["calls"]]
    assert names == ["count", "repost_entries", "commit", "count"]
