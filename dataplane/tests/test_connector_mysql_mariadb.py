"""MySQL / MariaDB connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.mysql_mariadb import MysqlMariadbConnector

FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "mysql_mariadb" / "customers.csv"
)
ACL = ("group:customer-master",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)


def _connector(path: Path) -> MysqlMariadbConnector:
    return MysqlMariadbConnector(
        path,
        table="customers",
        primary_key="customer_id",
        watermark="created_at",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )


def _export(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "customers.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_every_row_is_a_version_keyed_by_its_primary_key() -> None:
    items = list(_connector(FIXTURE).read_incremental(None))
    assert all(isinstance(item, ReadResult) for item in items)
    uris = [item.envelope.source_uri for item in items if isinstance(item, ReadResult)]
    assert uris == ["customers/C-01", "customers/C-02"]
    first = items[0]
    assert isinstance(first, ReadResult)
    assert first.envelope.modified_at == datetime(2026, 10, 1, 8, 0, tzinfo=UTC)
    assert first.envelope.acl_principals == ACL


def test_a_rerun_reads_the_boundary_row_again_and_no_older_row() -> None:
    items = list(_connector(FIXTURE).read_incremental("2026-10-02 09:30:00"))
    uris = [item.envelope.source_uri for item in items if isinstance(item, ReadResult)]
    assert uris == ["customers/C-02"]


def test_a_watermark_that_is_not_a_timestamp_is_dead_lettered(tmp_path: Path) -> None:
    path = _export(
        tmp_path,
        "customer_id,name,created_at\nC-09,Bad Row,not-a-date\nC-02,Globex,2026-10-02 09:30:00\n",
    )
    first, second = list(_connector(path).read_incremental(None))
    assert isinstance(first, RecordError)
    assert "created_at is not" in first.error
    assert isinstance(second, ReadResult)


def test_a_row_without_its_primary_key_is_dead_lettered(tmp_path: Path) -> None:
    path = _export(tmp_path, "customer_id,name,created_at\n,Nobody,2026-10-03 00:00:00\n")
    error = next(iter(_connector(path).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "customer_id" in error.error


def test_a_malformed_export_is_dead_lettered_as_a_whole(tmp_path: Path) -> None:
    path = _export(tmp_path, "customer_id,name\nC-01\n")
    error = next(iter(_connector(path).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert error.source_uri == "customers.csv"


def test_discover_names_the_export() -> None:
    assert list(_connector(FIXTURE).discover()) == ["customers.csv"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        MysqlMariadbConnector(
            FIXTURE,
            table="customers",
            primary_key="customer_id",
            watermark="created_at",
            acl_principals=(),
            load_id="load-1",
            ingested_at=INGESTED,
        )
