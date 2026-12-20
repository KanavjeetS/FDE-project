"""The Gate 5 teardown keeps ERPNext and ont.invoice in step (no stack needed).

The teardown used to call ERPNext unblock_invoice directly, outside the action path, so ont.invoice
kept the hold the test's action had mirrored: ont said held, ERPNext said released. Each held
invoice is now released through the action path (release_invoice), which writes ont.invoice in the
same transaction as the action. Only when the action path does not release it is ERPNext unblocked
directly, and then ont.invoice is cleared to match. An invoice ERPNext already shows released but
ont still shows held is cleared too.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from gate5.gate5_support import Cleanup, release_held


@dataclass
class World:
    """ERPNext and ont.invoice hold flags, and the calls the teardown made."""

    erp: dict[str, bool]
    ont: dict[str, bool]
    action_releases: bool = True
    calls: list[tuple[str, str]] = field(default_factory=list)

    def cleanup(self) -> Cleanup:
        return Cleanup(
            erp_held=self._erp_held,
            release_action=self._release_action,
            unblock=self._unblock,
            ont_held=self._ont_held,
            clear_ont=self._clear_ont,
        )

    def _erp_held(self, name: str) -> bool:
        return self.erp[name]

    def _ont_held(self, name: str) -> bool | None:
        return self.ont.get(name)

    def _release_action(self, name: str) -> bool:
        self.calls.append(("action", name))
        if not self.action_releases:
            return False
        self.erp[name] = False
        if name in self.ont:
            self.ont[name] = False
        return True

    def _unblock(self, name: str) -> None:
        self.calls.append(("unblock", name))
        self.erp[name] = False

    def _clear_ont(self, name: str) -> None:
        self.calls.append(("clear_ont", name))
        self.ont[name] = False


def test_a_held_invoice_is_released_through_the_action_path_and_ont_follows() -> None:
    world = World(erp={"A": True}, ont={"A": True})
    drift = release_held(["A"], world.cleanup())
    assert world.calls == [("action", "A")]
    assert world.erp == {"A": False}
    assert world.ont == {"A": False}
    assert drift == []


def test_when_the_action_path_does_not_release_erpnext_is_unblocked_and_ont_cleared() -> None:
    world = World(erp={"A": True}, ont={"A": True}, action_releases=False)
    drift = release_held(["A"], world.cleanup())
    assert world.calls == [("action", "A"), ("unblock", "A"), ("clear_ont", "A")]
    assert world.erp == {"A": False}
    assert world.ont == {"A": False}
    assert drift == []


def test_an_invoice_released_in_erpnext_but_held_in_ont_is_cleared_in_ont() -> None:
    # The drift the old teardown left: the test's hold was mirrored, the release was not.
    world = World(erp={"A": False}, ont={"A": True})
    drift = release_held(["A"], world.cleanup())
    assert world.calls == [("clear_ont", "A")]
    assert world.ont == {"A": False}
    assert drift == []


def test_an_invoice_already_in_step_is_left_alone() -> None:
    world = World(erp={"A": False}, ont={"A": False})
    assert release_held(["A"], world.cleanup()) == []
    assert world.calls == []


def test_an_invoice_with_no_ont_row_is_released_and_not_reported() -> None:
    world = World(erp={"A": True}, ont={})
    assert release_held(["A"], world.cleanup()) == []
    assert world.calls == [("action", "A")]


def test_an_invoice_still_out_of_step_after_the_cleanup_is_reported() -> None:
    world = World(erp={"A": True}, ont={"A": True}, action_releases=False)
    cleanup = world.cleanup()
    stuck = Cleanup(
        erp_held=cleanup.erp_held,
        release_action=cleanup.release_action,
        unblock=lambda _name: None,  # ERPNext ignores the unblock
        ont_held=cleanup.ont_held,
        clear_ont=cleanup.clear_ont,
    )
    drift = release_held(["A"], stuck)
    assert drift == ["A"]


@pytest.mark.parametrize("names", [[], ["A", "B"]])
def test_every_name_is_visited_once(names: list[str]) -> None:
    world = World(erp=dict.fromkeys(names, True), ont=dict.fromkeys(names, True))
    release_held(names, world.cleanup())
    assert [name for kind, name in world.calls if kind == "action"] == names
