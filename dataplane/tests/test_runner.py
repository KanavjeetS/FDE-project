"""Tests for the incremental runner (Phase 1, task 1.3).

The runner reads a connector from its saved cursor, writes each envelope through a sink with
retries, checkpoints the cursor after every record, and dead-letters what cannot be written
after the retries (or what the connector could not build). Re-running never reprocesses
what was already checkpointed.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.envelope import Envelope, hash_text
from ct_dataplane.runner import STREAM, RunSummary, run_incremental

INGESTED = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def envelope(uri: str, content: str | None = None) -> Envelope:
    return Envelope(
        source_system="tabular",
        source_uri=uri,
        content_hash=hash_text(content if content is not None else uri),
        mime_type="text/csv",
        ingested_at=INGESTED,
        load_id="load-1",
        payload={"uri": uri},
    )


class FakeConnector:
    """Yields items after the cursor. Cursor n is the position after item n (1-based)."""

    name = "tabular"

    def __init__(self, items: list[Envelope | RecordError]) -> None:
        self.items = items

    def discover(self) -> list[str]:
        return []

    def read_incremental(self, cursor: str | None) -> list[ReadResult | RecordError]:
        start = 0 if cursor is None else int(cursor)
        out: list[ReadResult | RecordError] = []
        for index, item in enumerate(self.items, start=1):
            if index <= start:
                continue
            if isinstance(item, RecordError):
                out.append(
                    RecordError(source_uri=item.source_uri, error=item.error, cursor=str(index))
                )
            else:
                out.append(ReadResult(envelope=item, cursor=str(index)))
        return out


class FlakySink:
    """Accepts envelopes; fails the first `failures[uri]` writes for a URI with OSError."""

    def __init__(self, failures: dict[str, int] | None = None) -> None:
        self.failures = dict(failures or {})
        self.accepted: list[Envelope] = []

    def accept(self, env: Envelope) -> bool:
        if self.failures.get(env.source_uri, 0) > 0:
            self.failures[env.source_uri] -= 1
            raise OSError("db busy")
        # The real sink (sinks.py) calls a version a duplicate only when this location already holds
        # this content. The same bytes at another location are a new version.
        if any(
            e.source_uri == env.source_uri and e.content_hash == env.content_hash
            for e in self.accepted
        ):
            return False
        self.accepted.append(env)
        return True


def run(
    connector: FakeConnector,
    sink: FlakySink,
    cursors: InMemoryCursorStore,
    dead: InMemoryDeadLetters,
    sleeps: list[float] | None = None,
) -> RunSummary:
    return run_incremental(
        connector,
        load_id="load-1",
        sink=sink,
        cursors=cursors,
        dead_letters=dead,
        attempts=3,
        base=0.1,
        cap=1.0,
        rng=random.Random(7),
        sleep=(sleeps if sleeps is not None else []).append,
    )


def test_every_record_is_written_and_the_cursor_is_checkpointed() -> None:
    connector = FakeConnector([envelope("u1"), envelope("u2"), envelope("u3")])
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()

    summary = run(connector, sink, cursors, dead)

    assert summary.new == 3
    assert summary.duplicate == 0
    assert summary.dead_lettered == 0
    assert [e.source_uri for e in sink.accepted] == ["u1", "u2", "u3"]
    assert cursors.get("tabular", STREAM) == "3"


def test_a_transient_write_error_is_retried_and_the_record_is_kept() -> None:
    connector = FakeConnector([envelope("u1"), envelope("u2")])
    sink, cursors, dead = FlakySink({"u2": 2}), InMemoryCursorStore(), InMemoryDeadLetters()
    sleeps: list[float] = []

    summary = run(connector, sink, cursors, dead, sleeps)

    assert summary.new == 2
    assert summary.dead_lettered == 0
    assert len(sleeps) == 2  # two retries before the third attempt succeeds


def test_a_record_that_keeps_failing_is_dead_lettered_and_the_run_goes_on() -> None:
    connector = FakeConnector([envelope("u1"), envelope("u2"), envelope("u3")])
    sink, cursors, dead = FlakySink({"u2": 99}), InMemoryCursorStore(), InMemoryDeadLetters()

    summary = run(connector, sink, cursors, dead)

    assert summary.new == 2
    assert summary.dead_lettered == 1
    assert len(dead.letters) == 1
    letter = dead.letters[0]
    assert letter.source_uri == "u2"
    assert letter.attempts == 3
    assert "db busy" in letter.error
    # The cursor moves past the dead letter, so one bad record cannot block the stream.
    assert cursors.get("tabular", STREAM) == "3"


def test_a_record_the_connector_could_not_build_is_dead_lettered_without_retries() -> None:
    connector = FakeConnector(
        [envelope("u1"), RecordError(source_uri="u2", error="bad csv", cursor="")]
    )
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()
    sleeps: list[float] = []

    summary = run(connector, sink, cursors, dead, sleeps)

    assert summary.new == 1
    assert summary.dead_lettered == 1
    assert dead.letters[0].attempts == 1
    assert dead.letters[0].error == "bad csv"
    assert sleeps == []
    assert cursors.get("tabular", STREAM) == "2"


def test_a_second_run_resumes_from_the_cursor_and_writes_nothing_new() -> None:
    connector = FakeConnector([envelope("u1"), envelope("u2")])
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()
    run(connector, sink, cursors, dead)

    second = run(connector, sink, cursors, dead)

    assert second.new == 0
    assert second.duplicate == 0
    assert len(sink.accepted) == 2


def test_a_saved_cursor_is_the_resume_point() -> None:
    connector = FakeConnector([envelope("u1"), envelope("u2"), envelope("u3")])
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()
    cursors.set("tabular", STREAM, "2", "load-0")

    summary = run(connector, sink, cursors, dead)

    assert summary.new == 1
    assert [e.source_uri for e in sink.accepted] == ["u3"]


def test_identical_content_at_another_location_is_a_new_version() -> None:
    connector = FakeConnector(
        [envelope("u1", content="same bytes"), envelope("u2", content="same bytes")]
    )
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()

    summary = run(connector, sink, cursors, dead)

    assert summary.new == 2
    assert summary.duplicate == 0


def test_the_same_content_at_the_same_location_is_a_duplicate() -> None:
    connector = FakeConnector([envelope("u1", content="same bytes")])
    sink, cursors, dead = FlakySink(), InMemoryCursorStore(), InMemoryDeadLetters()
    run(connector, sink, cursors, dead)

    # A fresh cursor store: the rerun must read the record again and let the sink call it a repeat.
    again = FakeConnector([envelope("u1", content="same bytes")])
    summary = run(again, sink, InMemoryCursorStore(), dead)

    assert summary.new == 0
    assert summary.duplicate == 1
