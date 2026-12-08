"""Dead-letter sink: records that could not be processed (Phase 1, task 1.3).

A record is dead-lettered when the connector could not build it, or when writing it still fails
after every retry. The stream then moves on, so one bad record never blocks the others. The
row keeps enough to retry or investigate it: connector, source URI, load, attempts, error and the
cursor position (CONNECTORS.md rule 4). The runner redacts the error and the cursor first, so a
token in a link is not stored (ADR-14).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ct_dataplane.cursor import SqlExecutor


@dataclass(frozen=True)
class DeadLetter:
    connector: str
    source_uri: str
    load_id: str
    attempts: int
    error: str
    cursor_position: str | None = None


class DeadLetterSink(Protocol):
    def record(self, letter: DeadLetter) -> None: ...


class InMemoryDeadLetters:
    """Dead letters kept in a list; used by unit tests and dry runs."""

    def __init__(self) -> None:
        self.letters: list[DeadLetter] = []

    def record(self, letter: DeadLetter) -> None:
        self.letters.append(letter)


class SqlDeadLetters:
    """Dead letters in `ops.dead_letter`."""

    def __init__(self, db: SqlExecutor) -> None:
        self._db = db

    def record(self, letter: DeadLetter) -> None:
        self._db.execute(
            "INSERT INTO ops.dead_letter "
            "(connector, source_uri, load_id, attempts, error, cursor_position) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                letter.connector,
                letter.source_uri,
                letter.load_id,
                letter.attempts,
                letter.error,
                letter.cursor_position,
            ),
        )
