"""State machine of ont.action (PHASE_5_PLAN A2, DESIGN section 7)."""

from itertools import product

import pytest

from ct_actions.states import State, allowed_targets, can_move, is_terminal

ALLOWED_PAIRS = {
    (State.REQUESTED, State.ACCEPTED),
    (State.REQUESTED, State.REFUSED),
    (State.ACCEPTED, State.EXECUTED),
    (State.ACCEPTED, State.FAILED),
    (State.EXECUTED, State.UNDONE),
}


def test_state_values_match_ont_action() -> None:
    assert {state.value for state in State} == {
        "REQUESTED",
        "ACCEPTED",
        "REFUSED",
        "EXECUTED",
        "FAILED",
        "UNDONE",
    }


def test_happy_path_is_requested_accepted_executed_then_undone() -> None:
    assert can_move(State.REQUESTED, State.ACCEPTED)
    assert can_move(State.ACCEPTED, State.EXECUTED)
    assert can_move(State.EXECUTED, State.UNDONE)


def test_refusal_happens_before_acceptance() -> None:
    assert can_move(State.REQUESTED, State.REFUSED)


def test_failure_happens_during_execution() -> None:
    assert can_move(State.ACCEPTED, State.FAILED)


@pytest.mark.parametrize(("source", "target"), sorted(product(State, State)))
def test_can_move_is_exactly_the_allowed_pairs(source: State, target: State) -> None:
    assert can_move(source, target) is ((source, target) in ALLOWED_PAIRS)


@pytest.mark.parametrize("source", list(State))
def test_undone_is_reachable_only_from_executed(source: State) -> None:
    assert can_move(source, State.UNDONE) is (source is State.EXECUTED)


@pytest.mark.parametrize("state", list(State))
def test_no_self_transitions(state: State) -> None:
    assert not can_move(state, state)


@pytest.mark.parametrize("state", [State.REFUSED, State.FAILED, State.UNDONE])
def test_terminal_states_have_no_exits(state: State) -> None:
    assert is_terminal(state)
    assert allowed_targets(state) == frozenset()
    for target in State:
        assert not can_move(state, target)


@pytest.mark.parametrize("state", [State.REQUESTED, State.ACCEPTED, State.EXECUTED])
def test_non_terminal_states(state: State) -> None:
    assert not is_terminal(state)
    assert allowed_targets(state) != frozenset()


def test_executed_is_not_terminal_because_it_can_be_undone() -> None:
    assert allowed_targets(State.EXECUTED) == frozenset({State.UNDONE})


def test_allowed_targets_of_requested() -> None:
    assert allowed_targets(State.REQUESTED) == frozenset({State.ACCEPTED, State.REFUSED})


def test_unknown_state_string_is_not_a_state() -> None:
    with pytest.raises(ValueError, match="executed"):
        State("executed")
