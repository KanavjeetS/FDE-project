"""ERPNext connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.erpnext import ErpnextConnector

FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "erpnext" / "supplier_list.json"
)
ACL = ("group:procurement",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)


def _connector(path: Path) -> ErpnextConnector:
    return ErpnextConnector(
        path, doctype="Supplier", acl_principals=ACL, load_id="load-1", ingested_at=INGESTED
    )


def _resource(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "supplier_list.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_every_supplier_is_a_version_keyed_by_its_name() -> None:
    items = list(_connector(FIXTURE).read_incremental(None))
    assert all(isinstance(item, ReadResult) for item in items)
    uris = [item.envelope.source_uri for item in items if isinstance(item, ReadResult)]
    assert uris == ["Supplier/SUP-0001", "Supplier/SUP-0002"]
    first = items[0]
    assert isinstance(first, ReadResult)
    assert first.envelope.modified_at == datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
    assert first.envelope.acl_principals == ACL
    assert first.envelope.payload is not None
    assert first.envelope.payload["table"] == "Supplier"


def test_a_rerun_from_the_last_watermark_reads_only_newer_records() -> None:
    items = list(_connector(FIXTURE).read_incremental("2026-11-03 11:00:00"))
    uris = [item.envelope.source_uri for item in items if isinstance(item, ReadResult)]
    assert uris == ["Supplier/SUP-0002"]


def test_invalid_json_is_dead_lettered(tmp_path: Path) -> None:
    error = next(iter(_connector(_resource(tmp_path, "{oops")).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert error.error.startswith("invalid JSON")


def test_a_document_without_a_data_list_is_dead_lettered(tmp_path: Path) -> None:
    error = next(
        iter(_connector(_resource(tmp_path, '{"message": "denied"}')).read_incremental(None))
    )
    assert isinstance(error, RecordError)
    assert "no data list" in error.error


def test_a_record_with_a_bad_modified_stamp_is_dead_lettered(tmp_path: Path) -> None:
    text = '{"data": [{"name": "SUP-9", "modified": "2026/11/02"}]}'
    error = next(iter(_connector(_resource(tmp_path, text)).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "modified is not" in error.error


def test_discover_names_the_resource() -> None:
    assert list(_connector(FIXTURE).discover()) == ["supplier_list.json"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        ErpnextConnector(
            FIXTURE, doctype="Supplier", acl_principals=(), load_id="load-1", ingested_at=INGESTED
        )
