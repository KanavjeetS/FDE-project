"""Local-files connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.local_files import LocalFilesConnector
from ct_dataplane.envelope import sha256_hex

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "local_files"
ACL = ("group:ops",)
INGESTED = datetime(2026, 12, 5, tzinfo=UTC)


def _connector(root: Path) -> LocalFilesConnector:
    return LocalFilesConnector(root, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "local_files"
    shutil.copytree(FIXTURES, root)
    return root


def _by_uri(items: list[ReadResult | RecordError]) -> dict[str, ReadResult | RecordError]:
    keyed: dict[str, ReadResult | RecordError] = {}
    for item in items:
        keyed[item.envelope.source_uri if isinstance(item, ReadResult) else item.source_uri] = item
    return keyed


def test_text_files_are_carried_inline_with_their_acl(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    items = _by_uri(list(_connector(root).read_incremental(None)))
    note = items["inbox/note.txt"]
    assert isinstance(note, ReadResult)
    envelope = note.envelope
    assert envelope.mime_type == "text/plain"
    assert envelope.acl_principals == ACL
    assert envelope.payload is not None
    assert "Acme GmbH" in str(envelope.payload["text"])
    assert envelope.content_hash == sha256_hex((root / "inbox" / "note.txt").read_bytes())


def test_a_binary_file_is_referenced_by_blob_not_read_into_the_record(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "inbox" / "scan.bin").write_bytes(b"\xff\xfe\x00\x01")
    items = _by_uri(list(_connector(root).read_incremental(None)))
    scan = items["inbox/scan.bin"]
    assert isinstance(scan, ReadResult)
    assert scan.envelope.payload is None
    assert scan.envelope.blob_ref == "local://inbox/scan.bin"
    assert scan.envelope.mime_type == "application/octet-stream"
    assert scan.envelope.content_hash == sha256_hex(b"\xff\xfe\x00\x01")


def test_invalid_json_is_dead_lettered_with_the_reason(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "inbox" / "records.json").write_text("{not json", encoding="utf-8")
    items = _by_uri(list(_connector(root).read_incremental(None)))
    broken = items["inbox/records.json"]
    assert isinstance(broken, RecordError)
    assert broken.error.startswith("invalid JSON")


def test_a_changed_file_is_read_again_and_an_unchanged_one_is_not(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    first = list(_connector(root).read_incremental(None))
    cursor = first[-1].cursor
    target = root / "inbox" / "note.txt"
    target.write_text("Supplier call notes, revised.\n", encoding="utf-8")
    later = max(p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()) + 60_000_000_000
    os.utime(target, ns=(later, later))
    again = [i for i in _connector(root).read_incremental(cursor) if isinstance(i, ReadResult)]
    assert [r.envelope.source_uri for r in again] == ["inbox/note.txt"]


def test_discover_lists_every_file(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    assert sorted(_connector(root).discover()) == ["inbox/note.txt", "inbox/records.json"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        LocalFilesConnector(FIXTURES, acl_principals=(), load_id="load-1", ingested_at=INGESTED)
