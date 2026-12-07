"""SharePoint (Graph delta) connector tests (Phase 1, task 1.5). Mocked Graph; no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.rest_api import Transport
from ct_dataplane.connectors.sharepoint import SharepointConnector

FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "sharepoint" / "delta_page1.json"
)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)
START = "https://graph.partner.test/v1.0/drives/b-syn/root/delta"
NEXT = "https://graph.partner.test/v1.0/drives/b-syn/root/delta?page=2"
DELTA = "https://graph.partner.test/v1.0/drives/b-syn/root/delta?token=SYNTHETIC"
HOSTS = {"graph.partner.test": ["52.96.0.10"], "internal.test": ["10.0.0.9"]}


def _resolve(host: str) -> list[str]:
    if host not in HOSTS:
        raise OSError(f"no such host: {host}")
    return HOSTS[host]


def _item(item_id: str = "01SYN0001", **overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "id": item_id,
        "name": "budget.xlsx",
        "eTag": '"{SYN-1}"',
        "lastModifiedDateTime": "2026-11-01T09:00:00Z",
        "permissions": [{"principal": "group:finance-leads"}],
    }
    item.update(overrides)
    return item


def _page(value: list[object], *, next_link: str | None = None, delta: str | None = None) -> bytes:
    body: dict[str, Any] = {"value": value}
    if next_link is not None:
        body["@odata.nextLink"] = next_link
    if delta is not None:
        body["@odata.deltaLink"] = delta
    return json.dumps(body).encode("utf-8")


def _connector(
    pages: dict[str, bytes],
    calls: list[str] | None = None,
    resolve: Any = _resolve,
    start: str = START,
    graph_host: str = "graph.partner.test",
) -> SharepointConnector:
    def transport(url: str) -> bytes:
        if calls is not None:
            calls.append(url)
        if url not in pages:
            raise OSError(f"no page for {url}")
        return pages[url]

    transport_fn: Transport = transport
    return SharepointConnector(
        start,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=resolve,
        transport=transport_fn,
        graph_host=graph_host,
    )


def test_the_fixture_page_becomes_one_envelope_with_its_acl_and_delta_cursor() -> None:
    items = list(_connector({START: FIXTURE.read_bytes()}).read_incremental(None))
    assert len(items) == 1
    result = items[0]
    assert isinstance(result, ReadResult)
    assert result.envelope.source_uri == "sharepoint/01SYN0001"
    assert result.envelope.source_version == '"{SYN-1}"'
    assert result.envelope.acl_principals == ("group:finance-leads",)
    assert result.envelope.modified_at == datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    assert result.cursor == "https://graph.partner.test/delta?token=SYNTHETIC"


def test_next_links_are_followed_and_the_cursor_ends_at_the_delta_link() -> None:
    pages = {
        START: _page([_item("01SYN0001")], next_link=NEXT),
        NEXT: _page([_item("01SYN0002")], delta=DELTA),
        DELTA: _page([], delta=DELTA),
    }
    items = list(_connector(pages).read_incremental(None))
    assert [item.cursor for item in items if isinstance(item, ReadResult)] == [NEXT, DELTA]
    assert list(_connector(pages).read_incremental(DELTA)) == []


def test_an_item_with_no_readable_permissions_is_dead_lettered_and_the_page_goes_on() -> None:
    pages = {START: _page([_item("01SYN0009", permissions=[]), _item("01SYN0010")], delta=DELTA)}
    first, second = list(_connector(pages).read_incremental(None))
    assert isinstance(first, RecordError)
    assert "ACL cannot be kept" in first.error
    assert isinstance(second, ReadResult)
    assert second.envelope.source_uri == "sharepoint/01SYN0010"


def test_a_page_without_a_value_list_is_dead_lettered() -> None:
    error = next(iter(_connector({START: b'{"error": "denied"}'}).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "no value list" in error.error


def test_a_page_with_no_link_is_dead_lettered() -> None:
    error = next(iter(_connector({START: _page([_item()])}).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "neither" in error.error


def test_a_graph_host_that_resolves_to_a_private_address_is_refused_before_any_request() -> None:
    calls: list[str] = []
    connector = _connector(
        {}, calls, start="https://internal.test/v1.0/delta", graph_host="internal.test"
    )
    error = next(iter(connector.read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "private or reserved" in error.error
    assert calls == []


def test_a_timestamp_that_is_not_iso_is_dead_lettered() -> None:
    pages = {START: _page([_item(lastModifiedDateTime="last tuesday")], delta=DELTA)}
    error = next(iter(_connector(pages).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "not an ISO timestamp" in error.error


def test_a_timestamp_without_a_timezone_is_dead_lettered() -> None:
    pages = {START: _page([_item(lastModifiedDateTime="2026-11-01T09:00:00")], delta=DELTA)}
    error = next(iter(_connector(pages).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "no timezone" in error.error
