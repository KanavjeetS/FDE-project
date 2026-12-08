"""Regression tests for the connector review fixes (Phase 1, task 1.5; review of the connectors).

Each test pins one finding: a cursor that could go backwards, an uncaught timestamp, a connector
that raised mid-stream, symbolic links and escaping paths, a byte-order mark, an unreadable file,
an SSRF gap, a retry on a permanent error, a token in a URL, and a link to another host.
"""

from __future__ import annotations

import json
import os
import random
import urllib.error
from collections.abc import Iterator
from datetime import UTC, datetime
from http.client import HTTPMessage
from pathlib import Path

import pytest

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.erpnext import ErpnextConnector
from ct_dataplane.connectors.mysql_mariadb import MysqlMariadbConnector
from ct_dataplane.connectors.postgres_cdc import PostgresCdcConnector
from ct_dataplane.connectors.rest_api import (
    BlockedUrlError,
    RestApiConnector,
    Transport,
    guard_url,
    redact_url,
)
from ct_dataplane.connectors.sharepoint import SharepointConnector
from ct_dataplane.connectors.tabular import TabularConnector
from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.envelope import Envelope, hash_text
from ct_dataplane.runner import run_incremental

ACL = ("group:finance",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)
START = "https://api.partner.test/items?page=1"


def _split(items: Iterator[Item] | list[Item]) -> tuple[list[ReadResult], list[RecordError]]:
    good: list[ReadResult] = []
    bad: list[RecordError] = []
    for item in items:
        if isinstance(item, ReadResult):
            good.append(item)
        else:
            bad.append(item)
    return good, bad


# --- watermark connectors: ordering, cursor monotonic, saved cursor, ERPNext microseconds ---


def _export(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "customers.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_watermark_rows_are_read_oldest_first_so_the_cursor_only_moves_forward(
    tmp_path: Path,
) -> None:
    path = _export(
        tmp_path,
        "customer_id,name,created_at\n"
        "C-03,Initech,2026-10-03 08:00:00\n"
        "C-01,Acme,2026-10-01 08:00:00\n"
        "C-02,Globex,2026-10-02 09:30:00\n",
    )
    connector = MysqlMariadbConnector(
        path,
        table="customers",
        primary_key="customer_id",
        watermark="created_at",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )
    good, bad = _split(list(connector.read_incremental(None)))
    assert bad == []
    assert [item.envelope.source_uri for item in good] == [
        "customers/C-01",
        "customers/C-02",
        "customers/C-03",
    ]
    cursors = [item.cursor for item in good]
    assert cursors == sorted(cursors)


def test_a_saved_cursor_that_is_not_a_watermark_stops_the_stream_loudly(tmp_path: Path) -> None:
    path = _export(tmp_path, "customer_id,name,created_at\nC-01,Acme,2026-10-01 08:00:00\n")
    connector = MysqlMariadbConnector(
        path,
        table="customers",
        primary_key="customer_id",
        watermark="created_at",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )
    with pytest.raises(ValueError, match="not a watermark"):
        list(connector.read_incremental("yesterday"))


def test_erpnext_microsecond_watermarks_are_read_and_ordered(tmp_path: Path) -> None:
    resource = tmp_path / "supplier_list.json"
    resource.write_text(
        json.dumps(
            {
                "data": [
                    {"name": "SUP-2", "modified": "2026-11-02 10:00:00.500000"},
                    {"name": "SUP-1", "modified": "2026-11-02 10:00:00.250000"},
                ]
            }
        ),
        encoding="utf-8",
    )
    connector = ErpnextConnector(
        resource,
        doctype="Supplier",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )
    good, bad = _split(list(connector.read_incremental(None)))
    assert bad == []
    assert [item.envelope.source_uri for item in good] == ["Supplier/SUP-1", "Supplier/SUP-2"]
    assert good[0].envelope.modified_at == datetime(2026, 11, 2, 10, 0, 0, 250_000, tzinfo=UTC)

    later, _ = _split(list(connector.read_incremental("2026-11-02 10:00:00.250000")))
    assert [item.envelope.source_uri for item in later] == ["Supplier/SUP-1", "Supplier/SUP-2"]


# --- runner: a connector that raises mid-stream ---


class _AcceptAll:
    def accept(self, envelope: Envelope) -> bool:
        return True


class _StopsMidStream:
    """One good item, then a connector bug: the stream raises instead of yielding."""

    name = "tabular"

    def discover(self) -> list[str]:
        return []

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        yield ReadResult(
            envelope=Envelope(
                source_system="tabular",
                source_uri="a.csv",
                content_hash=hash_text("a"),
                mime_type="text/csv",
                ingested_at=INGESTED,
                load_id="load-1",
                payload={"uri": "a.csv"},
            ),
            cursor="1|a.csv",
        )
        raise RuntimeError("bad row in the source")


def test_a_connector_that_raises_mid_stream_is_dead_lettered_and_the_run_returns() -> None:
    cursors = InMemoryCursorStore()
    letters = InMemoryDeadLetters()
    summary = run_incremental(
        _StopsMidStream(),
        load_id="load-1",
        sink=_AcceptAll(),
        cursors=cursors,
        dead_letters=letters,
        attempts=1,
        base=0.0,
        cap=0.0,
        rng=random.Random(0),
        sleep=lambda _: None,
    )
    assert summary.new == 1
    assert summary.dead_lettered == 1
    assert summary.cursor == "1|a.csv"
    assert "bad row in the source" in letters.letters[0].error


# --- postgres CDC: timestamps and an unreadable change file ---

GOOD_CHANGE = (
    '{"lsn": "0/16B3748", "table": "orders", "op": "update", '
    '"row": {"order_id": "PO-1001", "amount": "1250.00"}, '
    '"updated_at": "2026-11-02T09:00:00Z"}'
)


def _cdc(path: Path) -> PostgresCdcConnector:
    return PostgresCdcConnector(
        path,
        table="orders",
        primary_key="order_id",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )


def _changes(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "changes.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_a_change_whose_timestamp_is_not_iso_is_dead_lettered_and_the_run_goes_on(
    tmp_path: Path,
) -> None:
    bad = GOOD_CHANGE.replace("2026-11-02T09:00:00Z", "last tuesday")
    good, errors = _split(list(_cdc(_changes(tmp_path, bad, GOOD_CHANGE)).read_incremental(None)))
    assert len(good) == 1
    assert len(errors) == 1
    assert "not an ISO timestamp" in errors[0].error


def test_a_change_with_a_timestamp_and_no_timezone_is_dead_lettered(tmp_path: Path) -> None:
    naive = GOOD_CHANGE.replace("2026-11-02T09:00:00Z", "2026-11-02T09:00:00")
    _, errors = _split(list(_cdc(_changes(tmp_path, naive)).read_incremental(None)))
    assert len(errors) == 1
    assert "no timezone" in errors[0].error


def test_a_change_file_that_cannot_be_read_is_one_dead_letter_not_a_crash(tmp_path: Path) -> None:
    good, errors = _split(list(_cdc(tmp_path / "missing.jsonl").read_incremental(None)))
    assert good == []
    assert len(errors) == 1
    assert "could not read change file" in errors[0].error


# --- file connectors: symbolic links, escaping paths, BOM, unreadable files ---


def _tabular(root: Path) -> TabularConnector:
    return TabularConnector(root, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_symbolic_link_in_the_drop_folder_is_refused_not_followed(tmp_path: Path) -> None:
    root = tmp_path / "drop"
    root.mkdir()
    outside = tmp_path / "outside.csv"
    outside.write_text("secret,value\n1,2\n", encoding="utf-8")
    (root / "ok.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    os.symlink(outside, root / "link.csv")

    good, bad = _split(list(_tabular(root).read_incremental(None)))
    assert [item.envelope.source_uri for item in good] == ["ok.csv"]
    assert [error.source_uri for error in bad] == ["link.csv"]
    assert "symbolic link refused" in bad[0].error


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symbolic links")
def test_a_linked_folder_is_refused_and_its_files_are_not_read(tmp_path: Path) -> None:
    root = tmp_path / "drop"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "leak.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    os.symlink(elsewhere, root / "linked")

    good, bad = _split(list(_tabular(root).read_incremental(None)))
    assert good == []
    assert [error.source_uri for error in bad] == ["linked"]
    assert "symbolic link refused" in bad[0].error


def test_a_csv_with_a_byte_order_mark_keeps_its_first_column_name(tmp_path: Path) -> None:
    (tmp_path / "orders.csv").write_bytes(b"\xef\xbb\xbfcustomer_id,name\nC-1,Acme\n")
    good, bad = _split(list(_tabular(tmp_path).read_incremental(None)))
    assert bad == []
    assert good[0].envelope.payload is not None
    assert good[0].envelope.payload["columns"] == ["customer_id", "name"]


def test_a_file_that_cannot_be_read_is_dead_lettered_and_the_others_still_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bad.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (tmp_path / "good.csv").write_text("a,b\n3,4\n", encoding="utf-8")

    def read_regular_file(path: Path, max_bytes: int = 0) -> bytes:
        if path.name == "bad.csv":
            raise PermissionError("denied")
        return path.read_bytes()

    monkeypatch.setattr("ct_dataplane.connectors.tabular.read_regular_file", read_regular_file)
    good, bad = _split(list(_tabular(tmp_path).read_incremental(None)))
    assert [item.envelope.source_uri for item in good] == ["good.csv"]
    assert [error.source_uri for error in bad] == ["bad.csv"]
    assert "could not read file: PermissionError" in bad[0].error


# --- REST: shared address space, token redaction, permanent errors ---


def test_shared_address_space_used_by_cloud_metadata_services_is_refused() -> None:
    with pytest.raises(BlockedUrlError):
        guard_url("https://api.partner.test/", lambda host: ["100.64.0.1"])


def test_a_token_in_a_url_is_redacted_and_the_user_info_is_dropped() -> None:
    shown = redact_url("https://user:pw@api.partner.test/items?page=2&token=abc123&name=x")
    assert shown == "https://api.partner.test/items?page=2&token=REDACTED&name=x"
    assert "abc123" not in shown
    assert "pw" not in shown


def test_a_url_that_cannot_be_parsed_is_shown_as_unreadable() -> None:
    assert redact_url("https://[::1/items") == "<unreadable URL>"


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(START, code, "status", HTTPMessage(), None)


def _resolve(host: str) -> list[str]:
    return ["93.184.216.34"]


def _rest(transport: Transport, sleeps: list[float], start: str = START) -> RestApiConnector:
    return RestApiConnector(
        start,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=transport,
        sleep=sleeps.append,
    )


def test_a_401_is_a_permanent_answer_and_is_not_retried() -> None:
    calls: list[str] = []
    sleeps: list[float] = []

    def transport(url: str) -> bytes:
        calls.append(url)
        raise _http_error(401)

    error = next(iter(_rest(transport, sleeps).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert len(calls) == 1
    assert sleeps == []


def test_a_404_is_a_permanent_answer_and_is_not_retried() -> None:
    calls: list[str] = []
    sleeps: list[float] = []

    def transport(url: str) -> bytes:
        calls.append(url)
        raise _http_error(404)

    error = next(iter(_rest(transport, sleeps).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert len(calls) == 1
    assert sleeps == []


def test_a_500_is_a_server_error_and_is_still_retried() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    body = b'{"items": []}'
    pending: list[Exception] = [_http_error(500)]

    def transport(url: str) -> bytes:
        calls.append(url)
        if pending:
            raise pending.pop(0)
        return body

    good = next(iter(_rest(transport, sleeps).read_incremental(None)))
    assert isinstance(good, ReadResult)
    assert len(calls) == 2
    assert len(sleeps) == 1


def test_a_failing_page_is_dead_lettered_with_its_token_redacted() -> None:
    tokened = "https://api.partner.test/items?page=1&access_token=SYNTHETIC-TOKEN"

    def transport(url: str) -> bytes:
        raise OSError("connection reset")

    error = next(iter(_rest(transport, [], start=tokened).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "SYNTHETIC-TOKEN" not in error.source_uri
    assert "access_token=REDACTED" in error.source_uri


# --- SharePoint: every page stays on the Graph host ---

GRAPH_START = "https://graph.partner.test/v1.0/drives/b-syn/root/delta"


def _graph_item() -> dict[str, object]:
    return {
        "id": "01SYN0001",
        "name": "budget.xlsx",
        "eTag": '"{SYN-1}"',
        "lastModifiedDateTime": "2026-11-01T09:00:00Z",
        "permissions": [{"principal": "group:finance-leads"}],
    }


def test_a_next_link_to_another_host_is_refused_and_never_fetched() -> None:
    calls: list[str] = []
    pages = {
        GRAPH_START: json.dumps(
            {"value": [_graph_item()], "@odata.nextLink": "https://evil.example/x?token=S"}
        ).encode("utf-8")
    }

    def transport(url: str) -> bytes:
        calls.append(url)
        if url not in pages:
            raise OSError(f"no page for {url}")
        return pages[url]

    connector = SharepointConnector(
        GRAPH_START,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=transport,
        graph_host="graph.partner.test",
    )
    good, bad = _split(list(connector.read_incremental(None)))
    assert len(good) == 1
    assert len(bad) == 1
    assert "not an https address on graph.partner.test" in bad[0].error
    assert calls == [GRAPH_START]


def test_by_default_the_connector_only_reads_from_the_microsoft_graph_host() -> None:
    calls: list[str] = []

    def transport(url: str) -> bytes:
        calls.append(url)
        return b"{}"

    connector = SharepointConnector(
        GRAPH_START, load_id="load-1", ingested_at=INGESTED, resolve=_resolve, transport=transport
    )
    _, bad = _split(list(connector.read_incremental(None)))
    assert len(bad) == 1
    assert "graph.microsoft.com" in bad[0].error
    assert calls == []
