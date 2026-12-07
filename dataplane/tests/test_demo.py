"""Demo tests (Phase 1, task 1.8). The same three checks as `make ingest-demo`, offline.

The sink is in memory and follows the SQL sink's rule (one row per source, location and content
hash). The bucket is a folder, and the converter is a fixed stand-in for Docling."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.connector import Connector
from ct_dataplane.connectors.s3 import Boto3Store, StoredObject
from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.demo import (
    FIXTURES,
    FixtureConverter,
    FolderObjectStore,
    _s3_store,
    build_connectors,
    changed_copy_check,
    run_pass,
    seed_objects,
)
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
    "s3",
    "documents",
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


class FakeBucket:
    """The listing and put calls seed_objects uses, held in memory."""

    def __init__(self, keys: list[str]) -> None:
        self.keys = set(keys)
        self.puts: list[str] = []

    def listing(self) -> list[StoredObject]:
        return [StoredObject(key=key, etag="e", last_modified_ns=1) for key in sorted(self.keys)]

    def put(self, key: str, data: bytes) -> None:
        self.puts.append(key)
        self.keys.add(key)


def _connectors(load_id: str) -> list[Connector]:
    return build_connectors(
        FIXTURES,
        load_id=load_id,
        ingested_at=NOW,
        store=FolderObjectStore(FIXTURES / "s3" / "objects"),
        converter=FixtureConverter(),
    )


def test_there_is_one_connector_for_each_built_source_type() -> None:
    names = {connector.name for connector in _connectors("t")}
    assert names == EXPECTED_SOURCES


def test_the_first_pass_loads_every_connector_and_the_second_adds_nothing() -> None:
    sink = MemorySink()
    first = run_pass(
        _connectors("t1"),
        load_id="t1",
        sink=sink,
        cursors=InMemoryCursorStore(),
        dead_letters=InMemoryDeadLetters(),
    )
    assert set(first) == EXPECTED_SOURCES
    assert all(summary.new > 0 for summary in first.values())

    second = run_pass(
        _connectors("t2"),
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
        _connectors("t1"),
        load_id="t1",
        sink=MemorySink(),
        cursors=InMemoryCursorStore(),
        dead_letters=dead,
    )
    tabular_dead = [(d.connector, d.source_uri) for d in dead.letters if d.connector == "tabular"]
    assert tabular_dead == [("tabular", "orders_bad.csv")]
    assert summaries["tabular"].new == 2


def test_the_sample_objects_and_documents_load_without_dead_letters() -> None:
    dead = InMemoryDeadLetters()
    summaries = run_pass(
        _connectors("t1"),
        load_id="t1",
        sink=MemorySink(),
        cursors=InMemoryCursorStore(),
        dead_letters=dead,
    )
    assert summaries["s3"].new == len(list((FIXTURES / "s3" / "objects").iterdir()))
    assert summaries["documents"].dead_lettered == 0
    assert [d for d in dead.letters if d.connector in {"s3", "documents"}] == []


def test_a_changed_copy_adds_exactly_one_version_and_leaves_the_fixtures_alone() -> None:
    sink = MemorySink()
    run_pass(
        _connectors("t1"),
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


def test_seeding_uploads_only_the_sample_objects_not_yet_in_the_bucket(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_bytes(b"a")
    (tmp_path / "b.csv").write_bytes(b"b")
    (tmp_path / "subfolder").mkdir()
    bucket = FakeBucket(["demo/a.csv"])

    uploaded, already = seed_objects(bucket, tmp_path)  # type: ignore[arg-type]  # fake bucket

    assert uploaded == ["demo/b.csv"]
    assert already == ["demo/a.csv"]
    assert bucket.puts == ["demo/b.csv"]


def test_the_s3_store_is_built_from_the_settings_without_connecting() -> None:
    store = _s3_store(
        {
            "S3_ENDPOINT": "http://localhost:8333",
            "S3_ACCESS_KEY": "test-access-key",
            "S3_SECRET_KEY": "test-secret-key",
            "S3_BUCKET": "ct-raw",
        }
    )
    assert isinstance(store, Boto3Store)
