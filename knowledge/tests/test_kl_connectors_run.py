"""Task 8.6: the connector driver over the Phase 1 connectors (offline: fake store, fake converter).

Each Phase 1 connector gets the ACL and the URI prefix that acl.jsonl gives its location, so the
envelopes the pipeline stores carry the corpus permissions (ACL union to chunks, D12).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.local_files import LocalFilesConnector
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.envelope import Envelope, sha256_hex
from ct_dataplane.runner import RunSummary
from ct_knowledge.ingest import connectors_run as run_mod
from ct_knowledge.ingest.connectors_run import (
    SHAREPOINT_START,
    LocationAclConnector,
    build_connectors,
    load_location_acl,
    run_pass,
)
from ct_knowledge.ingest.convert import CachingConverter

INGESTED = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
ACL = {
    ("local_files", "files/txt/DOC-1.md"): ("group:legal", "role:buyer"),
    ("documents", "docs/DOC-3.md"): ("group:finance",),
    ("tabular", "tables/t.csv"): ("group:finance", "role:ap_clerk"),
    ("postgres_cdc", "supplier_note/DOC-4"): ("group:procurement",),
    ("sharepoint", "sharepoint/DOC-5"): ("group:legal",),
    ("s3", "enterprise/s3/exec/DOC-6.md"): ("group:exec",),
}


class _Sink:
    def __init__(self) -> None:
        self.seen: list[Envelope] = []

    def accept(self, envelope: Envelope) -> bool:
        self.seen.append(envelope)
        return True


class _FakeStore:
    """An ObjectStore over a dict: listing, read and location."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = objects

    def listing(self) -> list[Any]:
        from ct_dataplane.connectors.s3 import StoredObject

        return [
            StoredObject(key=key, etag=sha256_hex(data), last_modified_ns=1_000_000_000)
            for key, data in sorted(self._objects.items())
        ]

    def read(self, key: str) -> bytes:
        return self._objects[key]

    def location(self, key: str) -> str:
        return f"s3://ct-raw/{key}"


class _FakeConverter:
    def to_text(self, data: bytes, suffix: str) -> str:
        return f"converted {suffix} {len(data)}\n"


def _corpus(root: Path) -> None:
    (root / "files/txt").mkdir(parents=True)
    (root / "files/txt/DOC-1.md").write_text("Title: One\nBody:\nNet 30 days.\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/DOC-3.md").write_text("Scanned note with EUR 40.00.\n", encoding="utf-8")
    (root / "tables").mkdir()
    (root / "tables/t.csv").write_text("vendor,amount\nvendorID_0001,10.00\n", encoding="utf-8")
    (root / "db").mkdir()
    event = {
        "lsn": "0/00000001",
        "op": "insert",
        "table": "supplier_note",
        "updated_at": "2026-01-02T09:00:00+00:00",
        "row": {"id": "DOC-4", "title": "Note", "body": "Renew for 12 months."},
    }
    (root / "db/changes.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    delta = root / "sharepoint/delta"
    delta.mkdir(parents=True)
    item = {
        "id": "DOC-5",
        "eTag": '"abc"',
        "lastModifiedDateTime": "2026-01-03T09:00:00Z",
        "permissions": [{"principal": "group:legal"}],
    }
    first = {"value": [item], "@odata.nextLink": SHAREPOINT_START + "?$skiptoken=2"}
    second = {"value": [], "@odata.deltaLink": SHAREPOINT_START + "?$deltatoken=9"}
    (delta / "page-0001.json").write_text(json.dumps(first), encoding="utf-8")
    (delta / "page-0002.json").write_text(json.dumps(second), encoding="utf-8")


def _connectors(root: Path, acl: dict[tuple[str, str], tuple[str, ...]]) -> list[Any]:
    store = _FakeStore({"enterprise/s3/exec/DOC-6.md": b"Exec note: approve in 2 days.\n"})
    return build_connectors(
        root,
        load_id="kl-test",
        ingested_at=INGESTED,
        store=store,  # type: ignore[arg-type]
        converter=_FakeConverter(),  # type: ignore[arg-type]
        acl=acl,
    )


def test_load_location_acl_reads_the_sidecar(tmp_path: Path) -> None:
    path = tmp_path / "acl.jsonl"
    rows = [
        {
            "principals": ["group:finance", "role:ap_clerk"],
            "source_system": "tabular",
            "source_uri": "tables/t.csv",
        },
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    acl = load_location_acl(path)
    assert acl == {("tabular", "tables/t.csv"): ("group:finance", "role:ap_clerk")}


def test_acl_connector_takes_the_sidecar_acl_and_prefix(tmp_path: Path) -> None:
    _corpus(tmp_path)
    inner = LocalFilesConnector(
        tmp_path / "files",
        acl_principals=("system:corpus",),
        load_id="kl-test",
        ingested_at=INGESTED,
    )
    wrapped = LocationAclConnector(inner, acl=ACL, prefix="files/")
    assert wrapped.name == "local_files"
    items = list(wrapped.read_incremental(None))
    assert len(items) == 1 and isinstance(items[0], ReadResult)
    envelope = items[0].envelope
    assert envelope.source_uri == "files/txt/DOC-1.md"
    assert envelope.acl_principals == ("group:legal", "role:buyer")
    assert wrapped.dead_keys == set() and wrapped.failed is False


def test_acl_connector_dead_letters_a_location_missing_from_the_sidecar(tmp_path: Path) -> None:
    _corpus(tmp_path)
    inner = LocalFilesConnector(
        tmp_path / "files",
        acl_principals=("system:corpus",),
        load_id="kl-test",
        ingested_at=INGESTED,
    )
    wrapped = LocationAclConnector(inner, acl={}, prefix="files/")
    items = list(wrapped.read_incremental(None))
    assert len(items) == 1 and isinstance(items[0], RecordError)
    assert "no ACL" in items[0].error
    # A location the sidecar no longer names has lost its ACL: it is recorded apart from the read
    # failures, so the pipeline purges it (fail closed) instead of keeping its old ACL.
    assert wrapped.no_acl_keys == {("local_files", "files/txt/DOC-1.md")}
    assert wrapped.dead_keys == set()


def test_run_pass_reports_locations_without_an_acl_apart_from_dead_records(
    tmp_path: Path,
) -> None:
    _corpus(tmp_path)
    acl = {key: value for key, value in ACL.items() if key != ("local_files", "files/txt/DOC-1.md")}
    result = run_pass(
        _connectors(tmp_path, acl),
        load_id="kl-test",
        sink=_Sink(),
        dead_letters=InMemoryDeadLetters(),
    )
    assert result.no_acl_keys == frozenset({("local_files", "files/txt/DOC-1.md")})
    assert result.dead_keys == frozenset()


class _Exploding:
    name = "tabular"

    def discover(self) -> list[str]:
        return []

    def read_incremental(self, cursor: str | None) -> Iterator[Any]:
        yield RecordError(source_uri="bad.csv", error="bad header", cursor="1")
        raise OSError("disk gone")


def test_acl_connector_records_a_failing_stream_and_its_dead_records() -> None:
    wrapped = LocationAclConnector(_Exploding(), acl=ACL, prefix="tables/")  # type: ignore[arg-type]
    with pytest.raises(OSError):
        list(wrapped.read_incremental(None))
    assert wrapped.failed is True
    assert ("tabular", "tables/bad.csv") in wrapped.dead_keys


def test_build_connectors_names_each_source_type_once(tmp_path: Path) -> None:
    _corpus(tmp_path)
    names = [connector.name for connector in _connectors(tmp_path, ACL)]
    assert names == ["documents", "local_files", "tabular", "postgres_cdc", "sharepoint", "s3"]


def test_run_pass_reads_every_source_with_the_corpus_acl(tmp_path: Path) -> None:
    _corpus(tmp_path)
    sink = _Sink()
    result = run_pass(
        _connectors(tmp_path, ACL),
        load_id="kl-test",
        sink=sink,
        dead_letters=InMemoryDeadLetters(),
    )
    uris = {envelope.source_uri: envelope for envelope in result.envelopes}
    assert set(uris) == {key[1] for key in ACL}
    for (system, uri), principals in ACL.items():
        assert uris[uri].source_system == system
        assert uris[uri].acl_principals == tuple(sorted(principals))
    assert result.failed_systems == frozenset()
    assert result.dead_keys == frozenset()
    assert all(isinstance(summary, RunSummary) for summary in result.summaries.values())
    assert len(sink.seen) == len(result.envelopes)


def test_run_pass_marks_a_failed_stream_and_keeps_the_others(tmp_path: Path) -> None:
    _corpus(tmp_path)

    class _Broken(_Exploding):
        name = "documents"

    connectors: list[Any] = [
        LocationAclConnector(_Broken(), acl=ACL, prefix="docs/"),  # type: ignore[arg-type]
        *_connectors(tmp_path, ACL)[1:],
    ]
    result = run_pass(
        connectors, load_id="kl-test", sink=_Sink(), dead_letters=InMemoryDeadLetters()
    )
    assert result.failed_systems == frozenset({"documents"})
    assert any(envelope.source_system == "tabular" for envelope in result.envelopes)


def test_run_pass_reads_the_whole_corpus_again_on_every_run(tmp_path: Path) -> None:
    _corpus(tmp_path)
    first = run_pass(
        _connectors(tmp_path, ACL), load_id="a", sink=_Sink(), dead_letters=InMemoryDeadLetters()
    )
    second = run_pass(
        _connectors(tmp_path, ACL), load_id="b", sink=_Sink(), dead_letters=InMemoryDeadLetters()
    )
    assert len(first.envelopes) == len(second.envelopes) == len(ACL)


class _CountingConverter:
    def __init__(self) -> None:
        self.calls: list[bytes] = []

    def to_text(self, data: bytes, suffix: str) -> str:
        self.calls.append(data)
        return f"text {len(data)} {suffix}"


def test_caching_converter_converts_each_content_once(tmp_path: Path) -> None:
    inner = _CountingConverter()
    converter = CachingConverter(inner, tmp_path / "cache")
    assert converter.to_text(b"%PDF one", ".pdf") == "text 8 .pdf"
    assert converter.to_text(b"%PDF one", ".pdf") == "text 8 .pdf"
    assert converter.to_text(b"%PDF two!", ".pdf") == "text 9 .pdf"
    assert inner.calls == [b"%PDF one", b"%PDF two!"]


def test_caching_converter_keys_on_the_suffix_too(tmp_path: Path) -> None:
    converter = CachingConverter(_CountingConverter(), tmp_path)
    assert converter.to_text(b"same", ".pdf").endswith(".pdf")
    assert converter.to_text(b"same", ".png").endswith(".png")


def test_sharepoint_start_url_is_on_the_graph_host() -> None:
    assert SHAREPOINT_START.startswith("https://graph.microsoft.com/")
    assert run_mod.GRAPH_ADDRESS
