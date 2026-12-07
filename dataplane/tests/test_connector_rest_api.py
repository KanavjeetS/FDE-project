"""REST connector and SSRF guard tests (Phase 1, task 1.5). No test opens a network socket."""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import HTTPMessage
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.rest_api import (
    DONE,
    RETRY_AFTER_CAP_SECONDS,
    BlockedUrlError,
    RestApiConnector,
    RetryableHttpError,
    Transport,
    _NoRedirect,
    guard_url,
    http_get,
    parse_retry_after,
)

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "rest_api" / "page1.json"
ACL = ("group:partner-feed",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)
START = "https://api.partner.test/items?page=1"
PAGE_TWO = "https://api.partner.test/items?page=2"
NOW = datetime(2026, 10, 21, 7, 27, 0, tzinfo=UTC)
HOSTS = {
    "api.partner.test": ["93.184.216.34"],
    "internal.test": ["10.0.0.5"],
    "metadata.test": ["169.254.169.254"],
}


def _resolve(host: str) -> list[str]:
    if host not in HOSTS:
        raise OSError(f"no such host: {host}")
    return HOSTS[host]


def _recorder(calls: list[str]) -> Transport:
    def transport(url: str) -> bytes:
        calls.append(url)
        return b"{}"

    return transport


def _connector(
    pages: dict[str, bytes],
    calls: list[str] | None = None,
    sleeps: list[float] | None = None,
    attempts: int = 3,
) -> RestApiConnector:
    def transport(url: str) -> bytes:
        if calls is not None:
            calls.append(url)
        if url not in pages:
            raise OSError(f"no page for {url}")
        return pages[url]

    return RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=transport,
        attempts=attempts,
        sleep=(sleeps if sleeps is not None else []).append,
    )


def _flaky(failures: list[Exception], body: bytes, calls: list[str]) -> Transport:
    """Raises each exception in turn, then serves body."""
    pending = list(failures)

    def transport(url: str) -> bytes:
        calls.append(url)
        if pending:
            raise pending.pop(0)
        return body

    return transport


def test_a_page_becomes_one_envelope_and_the_stream_ends() -> None:
    items = list(_connector({START: FIXTURE.read_bytes()}).read_incremental(None))
    assert len(items) == 1
    page = items[0]
    assert isinstance(page, ReadResult)
    assert page.envelope.source_uri == START
    assert page.envelope.acl_principals == ACL
    assert page.cursor == DONE
    assert page.envelope.payload is not None
    assert len(page.envelope.payload["items"]) == 2  # type: ignore[arg-type]


def test_next_links_are_followed_and_a_rerun_resumes_at_the_cursor() -> None:
    first_page = b'{"items": [{"id": "A-1"}], "next": "%s"}' % PAGE_TWO.encode()
    second_page = b'{"items": [{"id": "A-2"}], "next": null}'
    pages = {START: first_page, PAGE_TWO: second_page}
    items = list(_connector(pages).read_incremental(None))
    assert [item.envelope.source_uri for item in items if isinstance(item, ReadResult)] == [
        START,
        PAGE_TWO,
    ]
    resumed = list(_connector(pages).read_incremental(PAGE_TWO))
    assert [item.envelope.source_uri for item in resumed if isinstance(item, ReadResult)] == [
        PAGE_TWO
    ]
    # DONE is caught up, not finished for good: a rerun starts again at the first page.
    restarted = list(_connector(pages).read_incremental(DONE))
    assert [item.envelope.source_uri for item in restarted if isinstance(item, ReadResult)] == [
        START,
        PAGE_TWO,
    ]


def test_a_private_address_is_refused_before_any_request() -> None:
    calls: list[str] = []
    connector = RestApiConnector(
        "https://internal.test/admin",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_recorder(calls),
    )
    error = next(iter(connector.read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "private or reserved" in error.error
    assert calls == []


def test_a_cloud_metadata_address_is_refused() -> None:
    calls: list[str] = []
    connector = RestApiConnector(
        "https://metadata.test/latest/meta-data",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_recorder(calls),
    )
    error = next(iter(connector.read_incremental(None)))
    assert isinstance(error, RecordError)
    assert calls == []


def test_a_non_http_scheme_is_refused() -> None:
    with pytest.raises(BlockedUrlError, match="scheme 'file'"):
        guard_url("file:///etc/passwd", _resolve)


def test_a_url_without_a_host_is_refused() -> None:
    with pytest.raises(BlockedUrlError, match="no host"):
        guard_url("https:///items", _resolve)


@pytest.mark.parametrize(
    ("address", "blocked"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("192.168.1.1", True),
        ("169.254.169.254", True),
        ("0.0.0.0", True),  # noqa: S104 - an unspecified address, which the guard must refuse
        ("224.0.0.1", True),
        ("93.184.216.34", False),
    ],
)
def test_the_guard_blocks_non_public_addresses_and_allows_public_ones(
    address: str, blocked: bool
) -> None:
    def resolve(host: str) -> list[str]:
        return [address]

    if blocked:
        with pytest.raises(BlockedUrlError):
            guard_url("https://example.test/", resolve)
    else:
        guard_url("https://example.test/", resolve)


def test_a_redirect_is_refused_even_to_a_public_address() -> None:
    request = urllib.request.Request("https://api.partner.test/items")
    with pytest.raises(BlockedUrlError, match="redirect"):
        _NoRedirect().redirect_request(
            request, None, 302, "Found", {}, "https://api.partner.test/elsewhere"
        )


def test_invalid_json_stops_the_stream_with_a_dead_letter() -> None:
    calls: list[str] = []
    items = list(_connector({START: b"{oops"}, calls=calls).read_incremental(None))
    assert len(items) == 1
    error = items[0]
    assert isinstance(error, RecordError)
    assert error.error.startswith("invalid JSON")
    assert error.cursor == START
    assert calls == [START]  # a bad body is never retried


def test_a_page_without_an_items_list_is_dead_lettered() -> None:
    error = next(iter(_connector({START: b'{"data": []}'}).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "no items list" in error.error


def test_a_transport_failure_is_dead_lettered_with_the_url() -> None:
    error = next(iter(_connector({}).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert error.source_uri == START


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        RestApiConnector(START, acl_principals=(), load_id="load-1", ingested_at=INGESTED)


def test_a_429_waits_for_the_retry_after_the_server_asks_then_succeeds() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_flaky([RetryableHttpError(429, 7.0)], FIXTURE.read_bytes(), calls),
        sleep=sleeps.append,
    )

    items = list(connector.read_incremental(None))

    assert isinstance(items[0], ReadResult)
    assert sleeps == [7.0]
    assert calls == [START, START]


def test_a_retry_after_longer_than_the_cap_is_cut_to_the_cap() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_flaky([RetryableHttpError(503, 3600.0)], FIXTURE.read_bytes(), calls),
        sleep=sleeps.append,
    )

    assert isinstance(next(iter(connector.read_incremental(None))), ReadResult)
    assert sleeps == [RETRY_AFTER_CAP_SECONDS]


def test_a_429_without_retry_after_backs_off_with_jitter() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_flaky([RetryableHttpError(429, None)], FIXTURE.read_bytes(), calls),
        sleep=sleeps.append,
    )

    assert isinstance(next(iter(connector.read_incremental(None))), ReadResult)
    assert len(sleeps) == 1
    assert 0.0 <= sleeps[0] <= 1.0  # the first backoff ceiling is the base, 1 second


def test_other_transport_failures_are_retried_before_they_are_dead_lettered() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_flaky([OSError("connection reset")], FIXTURE.read_bytes(), calls),
        sleep=sleeps.append,
    )

    assert isinstance(next(iter(connector.read_incremental(None))), ReadResult)
    assert len(sleeps) == 1


def test_a_page_that_keeps_failing_is_dead_lettered_after_every_attempt() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        START,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_flaky([RetryableHttpError(429, 1.0)] * 5, b"{}", calls),
        attempts=3,
        sleep=sleeps.append,
    )

    error = next(iter(connector.read_incremental(None)))

    assert isinstance(error, RecordError)
    assert error.error == "HTTP 429"
    assert len(calls) == 3
    assert sleeps == [1.0, 1.0]


def test_a_blocked_url_is_never_retried() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    connector = RestApiConnector(
        "https://internal.test/admin",
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=_recorder(calls),
        sleep=sleeps.append,
    )

    assert isinstance(next(iter(connector.read_incremental(None))), RecordError)
    assert calls == []
    assert sleeps == []


def test_zero_attempts_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="attempts"):
        RestApiConnector(
            START, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED, attempts=0
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12", 12.0),
        ("0", 0.0),
        (None, None),
        ("soon", None),
        ("-5", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 60.0),
        ("Wed, 21 Oct 2026 07:00:00 GMT", 0.0),
    ],
)
def test_retry_after_is_read_as_seconds_or_as_an_http_date(
    value: str | None, expected: float | None
) -> None:
    assert parse_retry_after(value, NOW) == expected


class _FailingOpener:
    def __init__(self, error: urllib.error.HTTPError) -> None:
        self._error = error

    def open(self, url: str, timeout: float) -> None:
        raise self._error


def _http_error(code: int, headers: dict[str, str]) -> urllib.error.HTTPError:
    message = HTTPMessage()
    for name, value in headers.items():
        message[name] = value
    return urllib.error.HTTPError(START, code, "status", message, None)


def _with_opener(monkeypatch: pytest.MonkeyPatch, error: urllib.error.HTTPError) -> None:
    def build(*handlers: object) -> _FailingOpener:
        return _FailingOpener(error)

    monkeypatch.setattr(urllib.request, "build_opener", build)


def test_http_get_turns_429_into_a_retryable_error_with_its_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_opener(monkeypatch, _http_error(429, {"Retry-After": "5"}))
    with pytest.raises(RetryableHttpError) as raised:
        http_get(START)
    assert raised.value.status == 429
    assert raised.value.retry_after == 5.0


def test_http_get_turns_503_into_a_retryable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_opener(monkeypatch, _http_error(503, {}))
    with pytest.raises(RetryableHttpError) as raised:
        http_get(START)
    assert raised.value.retry_after is None


def test_http_get_passes_other_http_errors_through(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_opener(monkeypatch, _http_error(404, {}))
    with pytest.raises(urllib.error.HTTPError) as raised:
        http_get(START)
    assert raised.value.code == 404


def test_the_retry_wait_is_chosen_by_the_error_type() -> None:
    connector = _connector({})
    wait: Callable[[int, OSError], float] = connector._wait
    assert wait(0, RetryableHttpError(429, 2.5)) == 2.5
    assert 0.0 <= wait(0, OSError("reset")) <= 1.0
