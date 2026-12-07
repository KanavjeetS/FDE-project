"""Demo tests (Phase 1, task 1.8). The same three checks as `make ingest-demo`, with an in-memory
sink that follows the SQL sink's rule (one row per source, location and content hash)."""

from __future__ import annotations

from datetime import UTC, datetime

from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.demo import FIXTURES, build_connectors, changed_copy_check, run_pass
from ct_dataplane.envelope import Envelope

NOW = datetime(2026, 12, 8, tzinfo=UTC)
EXPECTED_SOURCES = {
    "tabular",
    "local_files",
    "xes_ocel",
    "gleif",
    "postgres_cdc",
    "mysql_mariadb",
    "erpnext",
    "rest_api",
    "sharepoint",
}


class MemorySink:
    def __init__(self) -> None:
        self._seen: set[tuple[str, str, str]] = set()

    def accept(self, envelope: Envelope) -> bool:
        key = (envelope.source_system, envelope.source_uri, envelope.content_hash)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


def _pass(sink: MemorySink, dead: InMemoryDeadLetters, load_id: str) -> dict[str, object]:
    summaries = run_pass(
        build_connectors(FIXTURES, load_id=load_id, ingested_at=NOW),
        load_id=load_id,
        sink=sink,
        cursors=InMemoryCursorStore(),
        dead_letters=dead,
    )
    return dict(summaries)


def test_there_is_one_connector_for_each_built_source_type() -> None:
    names = {
        connector.name for connector in build_connectors(FIXTURES, load_id="t", ingested_at=NOW)
    }
    assert names == EXPECTED_SOURCES


def test_the_first_pass_loads_every_connector_and_the_second_adds_nothing() -> None:
    sink = MemorySink()
    first = run_pass(
        build_connectors(FIXTURES, load_id="t1", ingested_at=NOW),
        load_id="t1",
        sink=sink,
        cursors=InMemoryCursorStore(),
        dead_letters=InMemoryDeadLetters(),
    )
    assert set(first) == EXPECTED_SOURCES
    assert all(summary.new > 0 for summary in first.values())

    second = run_pass(
        build_connectors(FIXTURES, load_id="t2", ingested_at=NOW),
        load_id="t2",
        sink=sink,
        cursors=InMemoryCursorStore(),
        dead_letters=InMemoryDeadLetters(),
    )
    assert sum(summary.new for summary in second.values()) == 0
    assert sum(summary.duplicate for summary in second.values()) > 0


def test_a_bad_file_is_dead_lettered_and_the_good_files_still_load() -> None:
    dead = InMemoryDeadLetters()
    summaries = run_pass(
        build_connectors(FIXTURES, load_id="t1", ingested_at=NOW),
        load_id="t1",
        sink=MemorySink(),
        cursors=InMemoryCursorStore(),
        dead_letters=dead,
    )
    tabular_dead = [(d.connector, d.source_uri) for d in dead.letters if d.connector == "tabular"]
    assert tabular_dead == [("tabular", "orders_bad.csv")]
    assert summaries["tabular"].new == 2


def test_a_changed_copy_adds_exactly_one_version_and_leaves_the_fixtures_alone() -> None:
    sink = MemorySink()
    run_pass(
        build_connectors(FIXTURES, load_id="t1", ingested_at=NOW),
        load_id="t1",
        sink=sink,
        cursors=InMemoryCursorStore(),
        dead_letters=InMemoryDeadLetters(),
    )
    before = sorted(
        (p.name, p.read_bytes()) for p in (FIXTURES / "tabular").iterdir() if p.is_file()
    )

    changed = changed_copy_check(sink=sink, stamp="t1", load_id="t3", ingested_at=NOW)

    assert (changed.new, changed.duplicate, changed.dead_lettered) == (1, 1, 1)
    after = sorted(
        (p.name, p.read_bytes()) for p in (FIXTURES / "tabular").iterdir() if p.is_file()
    )
    assert before == after
