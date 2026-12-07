"""Postgres CDC connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.postgres_cdc import PostgresCdcConnector

FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "postgres_cdc" / "changes.jsonl"
)
ACL = ("group:order-to-cash",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)
GOOD_UPDATE = (
    '{"lsn": "0/16B3748", "table": "orders", "op": "update", '
    '"row": {"order_id": "PO-1001", "amount": "1250.00"}, '
    '"updated_at": "2026-11-02T09:00:00Z"}'
)
GOOD_INSERT = (
    '{"lsn": "0/16B3800", "table": "orders", "op": "insert", '
    '"row": {"order_id": "PO-1004", "amount": "55.00"}, '
    '"updated_at": "2026-11-06T08:15:00Z"}'
)


def _connector(path: Path) -> PostgresCdcConnector:
    return PostgresCdcConnector(
        path,
        table="orders",
        primary_key="order_id",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )


def _log(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "changes.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_each_change_is_one_version_of_its_row(tmp_path: Path) -> None:
    items = list(_connector(FIXTURE).read_incremental(None))
    assert len(items) == 2
    update, insert = items
    assert isinstance(update, ReadResult)
    assert isinstance(insert, ReadResult)
    assert update.envelope.source_uri == "orders/PO-1001"
    assert update.envelope.source_version == "0/16B3748"
    assert update.envelope.modified_at == datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    assert update.envelope.acl_principals == ACL
    assert insert.envelope.source_uri == "orders/PO-1004"
    assert insert.envelope.payload is not None
    assert insert.envelope.payload["op"] == "insert"


def test_a_rerun_from_the_cursor_reads_only_the_new_changes(tmp_path: Path) -> None:
    path = _log(tmp_path, GOOD_UPDATE, GOOD_INSERT)
    first = list(_connector(path).read_incremental(None))
    assert isinstance(first[0], ReadResult)
    rest = list(_connector(path).read_incremental(first[0].cursor))
    assert [item.cursor for item in rest] == ["2"]


def test_a_line_that_is_not_json_is_dead_lettered_and_the_run_goes_on(tmp_path: Path) -> None:
    path = _log(tmp_path, "{not json", GOOD_INSERT)
    first, second = list(_connector(path).read_incremental(None))
    assert isinstance(first, RecordError)
    assert first.error.startswith("invalid JSON")
    assert first.cursor == "1"
    assert isinstance(second, ReadResult)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (GOOD_UPDATE.replace('"table": "orders"', '"table": "invoices"'), "not 'orders'"),
        (GOOD_UPDATE.replace('"op": "update"', '"op": "truncate"'), "unknown op"),
        (GOOD_UPDATE.replace('"order_id"', '"invoice_id"'), "primary key"),
        (GOOD_UPDATE.replace('"lsn": "0/16B3748", ', ""), "lacks lsn"),
        ("[1, 2]", "not a JSON object"),
    ],
)
def test_a_change_that_does_not_fit_the_table_is_dead_lettered(
    tmp_path: Path, line: str, reason: str
) -> None:
    items = list(_connector(_log(tmp_path, line)).read_incremental(None))
    assert len(items) == 1
    error = items[0]
    assert isinstance(error, RecordError)
    assert reason in error.error


def test_discover_names_the_change_file() -> None:
    assert list(_connector(FIXTURE).discover()) == ["changes.jsonl"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        PostgresCdcConnector(
            FIXTURE,
            table="orders",
            primary_key="order_id",
            acl_principals=(),
            load_id="load-1",
            ingested_at=INGESTED,
        )
