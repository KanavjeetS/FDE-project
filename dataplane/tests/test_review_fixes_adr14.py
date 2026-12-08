"""Tests for the fixes from the Phase 1 code and security reviews (task 1.9; ADR-14).

Covers redaction, the REST next-link rules and address ranges, the runner's stream key and dead
letters, the guarded file read, the S3 read cap and the comma rule for principals. The version
rule (A -> B -> A) and the ingest role's narrower grants are checked live in tests/smoke.
"""

from __future__ import annotations

import json
import os
import random
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from http.client import IncompleteRead
from pathlib import Path
from typing import Any

import pytest

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import UnsafeFileError, read_regular_file
from ct_dataplane.connectors.rest_api import (
    DONE,
    BlockedUrlError,
    RestApiConnector,
    _NoRedirect,
    guard_url,
)
from ct_dataplane.connectors.s3 import Boto3Store, StoreError
from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import InMemoryDeadLetters
from ct_dataplane.demo import run_pass
from ct_dataplane.envelope import Envelope, sha256_hex
from ct_dataplane.redact import redact_text, redact_url
from ct_dataplane.runner import STREAM, run_incremental

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
START = "https://api.partner.test/items?page=1"
ACL = ("group:partner-feed",)


# --- Redaction ---


def test_parameters_split_by_semicolons_are_redacted_too() -> None:
    shown = redact_url("https://api.partner.test/items?page=2;token=abc123;name=x")
    assert "abc123" not in shown
    assert "token=REDACTED" in shown
    assert "name=x" in shown


def test_short_sensitive_names_are_redacted_only_on_an_exact_match() -> None:
    shown = redact_url("https://h.test/cb?code=s3cret&jwt=e.y.j&postcode=1012&country_code=NL")
    assert "s3cret" not in shown
    assert "e.y.j" not in shown
    assert "postcode=1012" in shown
    assert "country_code=NL" in shown


def test_every_url_in_an_error_text_is_redacted_and_other_text_is_kept() -> None:
    text = "GET https://u:pw@h.test/x?sig=abc failed after 3 tries (cursor 12|a.csv)"
    shown = redact_text(text)
    assert shown == "GET https://h.test/x?sig=REDACTED failed after 3 tries (cursor 12|a.csv)"
    assert redact_text("12|a.csv") == "12|a.csv"


# --- REST: addresses that carry an IPv4 address inside IPv6 ---


@pytest.mark.parametrize(
    "address",
    ["64:ff9b::a9fe:a9fe", "64:ff9b:1::a00:1", "::a9fe:a9fe", "2002:a9fe:a9fe::1"],
)
def test_ipv6_ranges_that_embed_an_ipv4_address_are_refused(address: str) -> None:
    with pytest.raises(BlockedUrlError):
        guard_url("https://api.partner.test/", lambda host: [address])


def test_a_public_ipv6_address_still_passes() -> None:
    guard_url("https://api.partner.test/", lambda host: ["2606:2800:220:1:248:1893:25c8:1946"])


def test_a_refused_redirect_does_not_show_the_token_in_its_target() -> None:
    request = urllib.request.Request(START)
    with pytest.raises(BlockedUrlError) as raised:
        _NoRedirect().redirect_request(
            request, None, 302, "Found", {}, "https://evil.test/x?token=abc123"
        )
    assert "abc123" not in str(raised.value)


# --- REST: next links ---


def _rest(
    pages: dict[str, dict[str, Any]], requested: list[str], **options: Any
) -> RestApiConnector:
    def transport(url: str) -> bytes:
        requested.append(url)
        return json.dumps(pages[url]).encode("utf-8")

    return RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=NOW,
        resolve=lambda host: ["93.184.216.34"],
        transport=transport,
        sleep=lambda seconds: None,
        **options,
    )


def _page(following: str | None) -> dict[str, Any]:
    return {"items": [{"id": 1}], "next": following}


def test_a_next_link_to_another_host_is_not_followed_and_the_page_is_kept() -> None:
    requested: list[str] = []
    pages = {START: _page("https://elsewhere.test/items?page=2")}
    items = list(_rest(pages, requested).read_incremental(None))

    assert requested == [START]
    first, error = items
    assert isinstance(first, ReadResult) and first.cursor == DONE
    assert isinstance(error, RecordError) and error.cursor == DONE
    assert "leaves the start URL" in error.error


def test_a_next_link_that_switches_to_plain_http_is_not_followed() -> None:
    requested: list[str] = []
    pages = {START: _page("http://api.partner.test/items?page=2")}
    items = list(_rest(pages, requested).read_incremental(None))

    assert requested == [START]
    assert isinstance(items[-1], RecordError)


def test_a_next_link_cycle_stops_the_stream_instead_of_looping() -> None:
    second = "https://api.partner.test/items?page=2"
    requested: list[str] = []
    pages = {START: _page(second), second: _page(START)}
    items = list(_rest(pages, requested).read_incremental(None))

    assert requested == [START, second]
    assert [type(item).__name__ for item in items] == ["ReadResult", "ReadResult", "RecordError"]
    assert isinstance(items[1], ReadResult) and items[1].cursor == DONE
    assert isinstance(items[2], RecordError) and "repeats a page" in items[2].error


def test_a_run_reads_at_most_max_pages_and_resumes_at_the_next_page() -> None:
    def url(n: int) -> str:
        return f"https://api.partner.test/items?page={n}"

    pages = {url(n): _page(url(n + 1)) for n in range(1, 10)}
    requested: list[str] = []
    items = list(_rest(pages, requested, max_pages=3).read_incremental(None))

    assert requested == [url(1), url(2), url(3)]
    assert isinstance(items[-1], ReadResult) and items[-1].cursor == url(4)


def test_max_pages_must_be_at_least_one() -> None:
    with pytest.raises(ValueError, match="max_pages"):
        _rest({}, [], max_pages=0)


def test_a_saved_cursor_on_another_host_restarts_at_the_first_page() -> None:
    requested: list[str] = []
    pages = {START: _page(None)}
    list(_rest(pages, requested).read_incremental("https://elsewhere.test/items?page=7"))
    assert requested == [START]


def test_a_failure_outside_oserror_is_dead_lettered_for_the_page() -> None:
    def transport(url: str) -> bytes:
        raise IncompleteRead(b"partial")

    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=NOW,
        resolve=lambda host: ["93.184.216.34"],
        transport=transport,
    )
    (item,) = list(connector.read_incremental(None))
    assert isinstance(item, RecordError)
    assert item.cursor == START


# --- Runner: stream key and dead letters ---


def _envelope(uri: str) -> Envelope:
    return Envelope(
        source_system="tabular",
        source_uri=uri,
        content_hash=sha256_hex(uri.encode("utf-8")),
        mime_type="text/csv",
        ingested_at=NOW,
        load_id="load-1",
        acl_principals=("group:finance",),
        payload={"rows": []},
    )


class _Connector:
    name = "tabular"

    def __init__(self, items: list[Item], *, fail_with: Exception | None = None) -> None:
        self._items = items
        self._fail_with = fail_with
        self.cursors: list[str | None] = []

    def discover(self) -> list[str]:
        return []

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        self.cursors.append(cursor)
        yield from self._items
        if self._fail_with is not None:
            raise self._fail_with


class _Sink:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    def accept(self, envelope: Envelope) -> bool:
        if self._error is not None:
            raise self._error
        return True


def _run(
    connector: _Connector,
    cursors: InMemoryCursorStore,
    letters: InMemoryDeadLetters,
    *,
    sink: _Sink | None = None,
    stream: str = STREAM,
) -> None:
    run_incremental(
        connector,
        load_id="load-1",
        sink=sink or _Sink(),
        cursors=cursors,
        dead_letters=letters,
        attempts=1,
        base=0.0,
        cap=0.0,
        rng=random.Random(0),
        sleep=lambda seconds: None,
        stream=stream,
    )


def test_two_instances_of_one_type_keep_separate_cursors_when_given_their_own_streams() -> None:
    cursors = InMemoryCursorStore()
    letters = InMemoryDeadLetters()
    north = _Connector([ReadResult(_envelope("north.csv"), "10|north.csv")])
    south = _Connector([ReadResult(_envelope("south.csv"), "5|south.csv")])

    _run(north, cursors, letters, stream="north")
    _run(south, cursors, letters, stream="south")

    assert cursors.get("tabular", "north") == "10|north.csv"
    assert cursors.get("tabular", "south") == "5|south.csv"


def test_run_pass_refuses_two_connectors_of_one_type() -> None:
    with pytest.raises(ValueError, match="one connector per type"):
        run_pass(
            [_Connector([]), _Connector([])],
            load_id="load-1",
            sink=_Sink(),
            cursors=InMemoryCursorStore(),
            dead_letters=InMemoryDeadLetters(),
        )


def test_a_record_error_is_dead_lettered_with_its_redacted_cursor() -> None:
    cursor = "https://graph.test/delta?token=abc123"
    letters = InMemoryDeadLetters()
    error = RecordError(source_uri="https://graph.test/delta", error="gone", cursor=cursor)
    _run(_Connector([error]), InMemoryCursorStore(), letters)

    (letter,) = letters.letters
    assert letter.cursor_position == "https://graph.test/delta?token=REDACTED"


def test_a_failed_write_is_dead_lettered_with_its_cursor_and_a_redacted_error() -> None:
    letters = InMemoryDeadLetters()
    sink = _Sink(RuntimeError("upload to https://h.test/b?sig=s3cret failed"))
    _run(
        _Connector([ReadResult(_envelope("a.csv"), "7|a.csv")]),
        InMemoryCursorStore(),
        letters,
        sink=sink,
    )

    (letter,) = letters.letters
    assert letter.cursor_position == "7|a.csv"
    assert "s3cret" not in letter.error


def test_a_connector_failure_is_dead_lettered_with_the_saved_cursor_redacted() -> None:
    cursors = InMemoryCursorStore()
    cursors.set("tabular", STREAM, "https://h.test/p?token=abc123", "load-0")
    letters = InMemoryDeadLetters()
    _run(_Connector([], fail_with=RuntimeError("boom")), cursors, letters)

    (letter,) = letters.letters
    assert letter.source_uri == "tabular stream"
    assert letter.cursor_position == "https://h.test/p?token=REDACTED"
    assert letter.error == "boom"


# --- Guarded file read ---


def test_a_regular_file_is_read_whole(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes(b"a,b\n1,2\n")
    assert read_regular_file(path) == b"a,b\n1,2\n"


def test_a_link_swapped_in_for_a_file_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    link = tmp_path / "a.csv"
    link.symlink_to(secret)
    with pytest.raises(OSError):
        read_regular_file(link)


def test_a_pipe_is_refused_without_blocking(tmp_path: Path) -> None:
    pipe = tmp_path / "a.csv"
    os.mkfifo(pipe)
    with pytest.raises(UnsafeFileError, match="not a regular file"):
        read_regular_file(pipe)


def test_a_file_over_the_cap_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "big.csv"
    path.write_bytes(b"x" * 11)
    with pytest.raises(UnsafeFileError, match="larger than 10 bytes"):
        read_regular_file(path, max_bytes=10)


# --- S3 read cap ---


class _Body:
    def __init__(self, size: int) -> None:
        self._size = size

    def read(self, amt: int | None = None) -> bytes:
        size = self._size if amt is None else min(amt, self._size)
        return b"x" * size


class _Client:
    def __init__(self, size: int) -> None:
        self._size = size

    def get_object(self, **request: Any) -> dict[str, Any]:
        return {"Body": _Body(self._size)}


def test_an_s3_object_over_the_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ct_dataplane.connectors.s3.MAX_FILE_BYTES", 10)
    with pytest.raises(StoreError, match="larger than 10 bytes"):
        Boto3Store(_Client(11), bucket="ct-raw").read("demo/big.bin")
    assert Boto3Store(_Client(10), bucket="ct-raw").read("demo/ok.bin") == b"x" * 10


# --- Follow-up review: origins, locations, user-info, single-file connectors ---


def test_an_explicit_default_port_or_trailing_dot_is_the_same_origin() -> None:
    second = "https://api.partner.test.:443/items?page=2"
    requested: list[str] = []
    pages = {START: _page(second), second: _page(None)}
    items = list(_rest(pages, requested).read_incremental(None))

    assert requested == [START, second]
    assert all(isinstance(item, ReadResult) for item in items)


def test_pages_that_differ_only_in_a_redacted_value_stay_separate_locations() -> None:
    one = "https://api.partner.test/items?page_token=aaa111"
    two = "https://api.partner.test/items?page_token=bbb222"
    requested: list[str] = []
    pages = {START: _page(one), one: _page(two), two: _page(None)}
    items = list(_rest(pages, requested).read_incremental(None))

    uris = [item.envelope.source_uri for item in items if isinstance(item, ReadResult)]
    assert uris[0] == START  # nothing redacted: unchanged
    assert len(set(uris)) == 3
    assert not any("aaa111" in uri or "bbb222" in uri for uri in uris)
    assert all("page_token=REDACTED#url-sha256=" in uri for uri in uris[1:])


def test_a_password_with_an_unencoded_question_mark_is_not_shown() -> None:
    shown = redact_url("https://user:p?ss#w0rd@api.partner.test/items?page=1")
    assert shown == "https://api.partner.test/items?page=1"


def test_refused_single_files_are_record_errors_not_stream_failures(tmp_path: Path) -> None:
    from ct_dataplane.connectors.erpnext import ErpnextConnector
    from ct_dataplane.connectors.mysql_mariadb import MysqlMariadbConnector

    pipe = tmp_path / "export"
    os.mkfifo(pipe)
    erp = ErpnextConnector(
        pipe, doctype="Supplier", acl_principals=ACL, load_id="load-1", ingested_at=NOW
    )
    sql = MysqlMariadbConnector(
        pipe,
        table="customers",
        primary_key="customer_id",
        watermark="created_at",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=NOW,
    )
    for connector in (erp, sql):
        (item,) = list(connector.read_incremental(None))
        assert isinstance(item, RecordError)
        assert "UnsafeFileError" in item.error


# --- Application login (ADR-15) ---


def test_the_app_login_names_the_fix_when_its_password_is_missing() -> None:
    from ct_dataplane.db import MissingAppLoginError, connect_app

    with pytest.raises(MissingAppLoginError, match="make env"):
        connect_app({"PG_APP_USER": "ct_app", "PG_APP_PASSWORD": ""})


def test_a_refused_app_login_names_db_migrate_and_never_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    from ct_dataplane import db

    def refuse(**_: object) -> None:
        raise psycopg.OperationalError('password authentication failed for user "ct_app"')

    monkeypatch.setattr(db.psycopg, "connect", refuse)
    with pytest.raises(db.MissingAppLoginError, match="make db-migrate") as caught:
        db.connect_app({"PG_APP_PASSWORD": "s3cret-probe"})
    assert "s3cret-probe" not in str(caught.value)


# --- Principals ---


def test_a_principal_with_a_comma_is_refused() -> None:
    with pytest.raises(ValueError, match="comma"):
        Envelope(
            source_system="tabular",
            source_uri="a.csv",
            content_hash=sha256_hex(b"a"),
            mime_type="text/csv",
            ingested_at=NOW,
            load_id="load-1",
            acl_principals=("group:east,group:finance",),
            payload={"rows": []},
        )
