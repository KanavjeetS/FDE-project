"""State machine of ont.action: REQUESTED, ACCEPTED, REFUSED, EXECUTED, FAILED, UNDONE.

Pure: no database, no clock. The service (PHASE_5_PLAN 5.5) checks every move here before it
writes the new state. UNDONE is reachable only from EXECUTED; an undo is a new action with its
own audit record, and the original action is never deleted (DESIGN section 7).
"""

from enum import StrEnum
from typing import Final


class State(StrEnum):
    REQUESTED = "REQUESTED"
    ACCEPTED = "ACCEPTED"
    REFUSED = "REFUSED"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"
    UNDONE = "UNDONE"


_TRANSITIONS: Final[dict[State, frozenset[State]]] = {
    State.REQUESTED: frozenset({State.ACCEPTED, State.REFUSED}),
    State.ACCEPTED: frozenset({State.EXECUTED, State.FAILED}),
    State.EXECUTED: frozenset({State.UNDONE}),
    State.REFUSED: frozenset(),
    State.FAILED: frozenset(),
    State.UNDONE: frozenset(),
}


def allowed_targets(state: State) -> frozenset[State]:
    """The states a row in `state` may move to. Empty for a terminal state."""
    return _TRANSITIONS[state]


def can_move(source: State, target: State) -> bool:
    return target in _TRANSITIONS[source]


def is_terminal(state: State) -> bool:
    return not _TRANSITIONS[state]
