"""Unit tests of the bridge HTTP client (Phase 2, task 2.17; spec sections 2.5, U12-U17 and U34).

No network: the route is bridge_fakes.FakeBulkApi, the token endpoint FakeKeycloak, the clock and
the sleep are injected. U34 starts a real HTTP server on 127.0.0.1 port 0.
"""

from __future__ import annotations

import json
import random
import threading
import urllib.error
from collections.abc import Iterator, Mapping
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from bridge_fakes import (
    FakeBulkApi,
    FakeClock,
    FakeKeycloak,
    FakeSleep,
    Recorded,
    error_response,
    json_response,
)

from ct_dataplane.bridge.batcher import OBJECT_PHASE, Batch, Batcher, new_run_id
from ct_dataplane.bridge.client import (
    AuthFailure,
    BatchRefused,
    BulkClient,
    ConfigError,
    Response,
    RetriesExhausted,
    TokenSource,
    UrllibTransport,
    urllib_transport,
)
from ct_dataplane.bridge.fixture import COLUMNS, generate
from ct_dataplane.bridge.mapping import object_op

_fixture = cache(generate)  # built once per session: the fixture is pure and seeded
API = "https://gateway.test"
TOKEN_URL = "https://keycloak.test/auth/realms/openfoundry/protocol/openid-connect/token"  # noqa: S105
CLIENT_ID = "ct-bridge"
SECRET = "not-a-real-secret"  # noqa: S105 - a sentinel for the secrecy tests, not a credential


def _batch() -> Batch:
    """A batch the fake route accepts: one valid Organization object from the fixture."""
    row = dict(zip(COLUMNS["organization"], _fixture().rows["organization"][0], strict=True))
    batcher = Batcher(new_run_id(), OBJECT_PHASE)
    batcher.add(object_op("Organization", row))
    batch = batcher.flush()
    assert batch is not None
    return batch


class RaisingTransport:
    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.calls = 0

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        self.calls += 1
        raise self._error


def _client(
    bulk: FakeBulkApi,
    keycloak: FakeKeycloak,
    sleep: FakeSleep,
    *,
    clock: FakeClock | None = None,
    attempts: int = 6,
) -> BulkClient:
    tokens = TokenSource(TOKEN_URL, CLIENT_ID, SECRET, keycloak, clock=clock or FakeClock())
    return BulkClient(
        API,
        tokens,
        bulk,
        attempts=attempts,
        rng=random.Random(0),
        sleep=sleep,
    )


# U12
def test_the_token_is_fetched_once_for_three_posts() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    client = _client(bulk, keycloak, sleep)
    batch = _batch()
    for _ in range(3):
        client.post(batch)
    assert keycloak.issued == 1
    assert sleep.delays == []


def test_the_token_is_refreshed_when_less_than_60_seconds_remain() -> None:
    clock = FakeClock()
    keycloak = FakeKeycloak(CLIENT_ID, SECRET, expires_in=300)
    tokens = TokenSource(TOKEN_URL, CLIENT_ID, SECRET, keycloak, clock=clock)
    first = tokens.get()
    clock.advance(100)
    assert tokens.get() == first
    clock.advance(141)  # 241 s elapsed: 59 s remain
    second = tokens.get()
    assert second != first
    assert keycloak.issued == 2


def test_a_401_triggers_one_token_refresh_and_one_retry() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(401, "UNAUTHENTICATED")]
    result = _client(bulk, keycloak, sleep).post(_batch())
    assert result.attempts == 2
    assert keycloak.issued == 2
    assert result.objects.created == 1


def test_a_second_401_is_an_auth_failure() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(401, "UNAUTHENTICATED"), error_response(401, "UNAUTHENTICATED")]
    with pytest.raises(AuthFailure):
        _client(bulk, keycloak, sleep).post(_batch())


# U13
def test_a_429_with_retry_after_sleeps_that_many_seconds_then_succeeds() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(429, "RATE_LIMITED", headers={"Retry-After": "2"})]
    result = _client(bulk, keycloak, sleep).post(_batch())
    assert sleep.delays == [2.0]
    assert result.attempts == 2


def test_two_503s_then_success_sleep_twice_with_backoff() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(503, "BATCH_TIMEOUT", retryable=True)] * 2
    result = _client(bulk, keycloak, sleep).post(_batch())
    assert len(sleep.delays) == 2
    assert all(0.0 <= delay <= 8.0 for delay in sleep.delays)
    assert result.attempts == 3


def test_six_503s_exhaust_the_retries() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(503, "BATCH_TIMEOUT", retryable=True)] * 6
    with pytest.raises(RetriesExhausted):
        _client(bulk, keycloak, sleep).post(_batch())
    assert len(bulk.requests) == 6
    assert len(sleep.delays) == 5


# U14
def test_a_400_is_refused_at_once_with_its_issues() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(400, "VALIDATION_ERROR", errors=[(17, "REQUIRED", "amountEur")])]
    with pytest.raises(BatchRefused) as caught:
        _client(bulk, keycloak, sleep).post(_batch())
    assert caught.value.status == 400
    assert caught.value.code == "VALIDATION_ERROR"
    assert caught.value.issues == ((17, "REQUIRED", "amountEur"),)
    assert caught.value.retryable is False
    assert len(bulk.requests) == 1
    assert sleep.delays == []


# U15
def test_a_409_is_refused_and_a_404_is_a_config_error() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(409, "CARDINALITY_VIOLATION")]
    with pytest.raises(BatchRefused):
        _client(bulk, keycloak, sleep).post(_batch())
    bulk.script = [json_response(404, {})]
    with pytest.raises(ConfigError):
        _client(bulk, keycloak, sleep).post(_batch())


def test_a_403_is_an_auth_failure() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(403, "FORBIDDEN")]
    with pytest.raises(AuthFailure):
        _client(bulk, keycloak, sleep).post(_batch())


def test_six_connection_errors_exhaust_the_retries() -> None:
    keycloak, sleep = FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    transport = RaisingTransport(urllib.error.URLError("connection refused"))
    client = BulkClient(
        API,
        TokenSource(TOKEN_URL, CLIENT_ID, SECRET, keycloak, clock=FakeClock()),
        transport,
        rng=random.Random(0),
        sleep=sleep,
    )
    with pytest.raises(RetriesExhausted):
        client.post(_batch())
    assert transport.calls == 6


# U16
def test_the_secret_and_the_token_never_reach_a_url_or_a_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(503, "BATCH_TIMEOUT", retryable=True)]
    client = _client(bulk, keycloak, sleep)
    client.post(_batch())
    token_value = "TOKEN-1"  # noqa: S105 - the fake token value, checked to stay out of URLs
    urls = [call.url for call in keycloak.calls] + [call.url for call in bulk.requests]
    assert all(SECRET not in url and token_value not in url for url in urls)
    form = keycloak.calls[0].body or b""
    assert SECRET.encode() in form
    assert all(SECRET.encode() not in (call.body or b"") for call in bulk.requests)

    wrong = FakeKeycloak(CLIENT_ID, "wrong-secret")
    with pytest.raises(AuthFailure) as refused:
        _client(FakeBulkApi(), wrong, FakeSleep()).post(_batch())
    assert SECRET not in str(refused.value)
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err


# U17
def test_a_500_audit_write_failed_is_retried_then_succeeds() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(500, "AUDIT_WRITE_FAILED", retryable=True)]
    result = _client(bulk, keycloak, sleep).post(_batch())
    assert result.attempts == 2
    assert len(sleep.delays) == 1


def test_a_500_that_is_not_retryable_is_refused_at_once() -> None:
    bulk, keycloak, sleep = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    bulk.script = [error_response(500, "INTERNAL_ERROR", retryable=False)]
    with pytest.raises(BatchRefused):
        _client(bulk, keycloak, sleep).post(_batch())
    assert len(bulk.requests) == 1


def test_a_token_refusal_by_the_token_endpoint_is_an_auth_failure() -> None:
    bulk, sleep = FakeBulkApi(), FakeSleep()
    keycloak = FakeKeycloak(CLIENT_ID, "wrong-secret")
    tokens = TokenSource(TOKEN_URL, CLIENT_ID, SECRET, keycloak, clock=FakeClock())
    with pytest.raises(AuthFailure):
        tokens.get()
    assert bulk.requests == []
    assert sleep.delays == []


def test_the_bulk_request_carries_a_bearer_token_and_json_body() -> None:
    bulk, keycloak = FakeBulkApi(), FakeKeycloak(CLIENT_ID, SECRET)
    _client(bulk, keycloak, FakeSleep()).post(_batch())
    request: Recorded = bulk.requests[0]
    assert request.method == "POST"
    assert request.url == f"{API}/api/v1/bulk/upsert"
    assert request.headers["Authorization"] == "Bearer TOKEN-1"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.body or b"")["batchId"].endswith(".o0001")


# U34
class _Echo(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path.startswith("/slow"):
            threading.Event().wait(0.5)
            self.send_response(200)
            self.end_headers()
            return
        if self.path.startswith("/busy"):
            payload = json.dumps({"error": {"code": "BATCH_TIMEOUT"}}).encode()
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        payload = b"echo:" + body
        self.send_response(200)
        self.send_header("X-Test", "yes")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def http_base() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_urllib_transport_round_trips_status_body_and_headers(http_base: str) -> None:
    response = urllib_transport("POST", f"{http_base}/echo", {"X-Req": "1"}, b"ping", 5.0)
    assert response.status == 200
    assert response.body == b"echo:ping"
    assert response.headers["x-test"] == "yes"


def test_urllib_transport_returns_an_http_error_as_a_response(http_base: str) -> None:
    response = urllib_transport("POST", f"{http_base}/busy", {}, b"", 5.0)
    assert response.status == 503
    assert response.headers["retry-after"] == "1"
    assert b"BATCH_TIMEOUT" in response.body


def test_a_socket_timeout_surfaces_as_a_retryable_os_error(http_base: str) -> None:
    with pytest.raises(OSError):
        urllib_transport("POST", f"{http_base}/slow", {}, b"", 0.05)


def test_the_bulk_client_retries_a_socket_timeout(http_base: str) -> None:
    keycloak, sleep = FakeKeycloak(CLIENT_ID, SECRET), FakeSleep()
    client = BulkClient(
        f"{http_base}/slow",  # the handler sleeps past the 0.05 s timeout on this prefix
        TokenSource(TOKEN_URL, CLIENT_ID, SECRET, keycloak, clock=FakeClock()),
        UrllibTransport(),
        attempts=2,
        rng=random.Random(0),
        sleep=sleep,
        timeout=0.05,
    )
    with pytest.raises(RetriesExhausted):
        client.post(_batch())
    assert len(sleep.delays) == 1


def test_an_error_body_is_not_part_of_the_refusal_text() -> None:
    refused = BatchRefused(400, "VALIDATION_ERROR", ((1, "REQUIRED", "amountEur"),))
    assert "amountEur" not in str(refused)
    assert "VALIDATION_ERROR" in str(refused)


def test_batch_phase_constant_is_the_object_marker() -> None:
    assert OBJECT_PHASE == "o"
