"""Tabular connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases.

The fixtures are copied to tmp_path, so a test that edits a file never touches the recorded
fixtures (the checksum test would catch that).
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.tabular import TabularConnector
from ct_dataplane.envelope import sha256_hex

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "tabular"
ACL = ("group:procurement",)
INGESTED = datetime(2026, 12, 5, tzinfo=UTC)


def _connector(root: Path) -> TabularConnector:
    return TabularConnector(root, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "tabular"
    shutil.copytree(FIXTURES, root)
    return root


def _split(items: Iterable[Item]) -> tuple[list[ReadResult], list[RecordError]]:
    materialised = list(items)  # a generator can only be read once
    results = [item for item in materialised if isinstance(item, ReadResult)]
    errors = [item for item in materialised if isinstance(item, RecordError)]
    return results, errors


def test_a_good_file_becomes_one_envelope_with_its_hash_and_acl(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    results, _ = _split(_connector(root).read_incremental(None))
    envelope = {r.envelope.source_uri: r.envelope for r in results}["orders.csv"]
    assert envelope.source_system == "tabular"
    assert envelope.content_hash == sha256_hex((root / "orders.csv").read_bytes())
    assert envelope.mime_type == "text/csv"
    assert envelope.acl_principals == ACL
    assert envelope.payload is not None
    assert envelope.payload["columns"] == [
        "order_id",
        "supplier",
        "amount",
        "currency",
        "order_date",
    ]
    rows = envelope.payload["rows"]
    assert isinstance(rows, list)
    assert len(rows) == 3
    # The 1948 date is kept as the source gave it (DESIGN section 4: flag, never fix).
    assert rows[2] == {
        "order_id": "PO-1003",
        "supplier": "Initech SA",
        "amount": "410.00",
        "currency": "EUR",
        "order_date": "1948-01-26",
    }


def test_a_ragged_row_dead_letters_the_whole_file_with_its_line(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _, errors = _split(_connector(root).read_incremental(None))
    assert [e.source_uri for e in errors] == ["orders_bad.csv"]
    assert "line 3" in errors[0].error


def test_reading_from_the_last_cursor_returns_nothing_when_nothing_changed(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    items = list(_connector(root).read_incremental(None))
    assert list(_connector(root).read_incremental(items[-1].cursor)) == []


def test_a_changed_file_yields_exactly_one_new_version(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    first = list(_connector(root).read_incremental(None))
    first_hash = {r.envelope.source_uri: r.envelope.content_hash for r in _split(first)[0]}[
        "orders.csv"
    ]
    target = root / "orders.csv"
    target.write_text(
        target.read_text(encoding="utf-8") + "PO-1004,Acme GmbH,55.00,EUR,2026-11-06\n",
        encoding="utf-8",
    )
    later = max(p.stat().st_mtime_ns for p in root.glob("*.csv")) + 60_000_000_000
    os.utime(target, ns=(later, later))

    new, errors = _split(_connector(root).read_incremental(first[-1].cursor))
    assert [r.envelope.source_uri for r in new] == ["orders.csv"]
    assert errors == []
    assert new[0].envelope.content_hash != first_hash


def test_discover_lists_csv_files_only(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "notes.txt").write_text("not csv", encoding="utf-8")
    assert sorted(_connector(root).discover()) == [
        "orders.csv",
        "orders_archive.csv",
        "orders_bad.csv",
    ]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        TabularConnector(FIXTURES, acl_principals=(), load_id="load-1", ingested_at=INGESTED)


def _single_error(tmp_path: Path, text: str) -> RecordError:
    root = tmp_path / "tabular"
    root.mkdir()
    (root / "one.csv").write_text(text, encoding="utf-8")
    _, errors = _split(_connector(root).read_incremental(None))
    assert len(errors) == 1
    return errors[0]


def test_an_empty_file_is_dead_lettered_for_having_no_header(tmp_path: Path) -> None:
    assert "no header row" in _single_error(tmp_path, "").error


def test_a_duplicate_header_name_is_dead_lettered(tmp_path: Path) -> None:
    assert "non-blank and unique" in _single_error(tmp_path, "a,a\n1,2\n").error
