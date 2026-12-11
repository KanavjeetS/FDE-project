"""Tests for the mock action service (task 2.15, spec section 4).

The mock answers the same HTTP contract that the Phase 5 actions/ service will give (spec 4.1), so
open-foundry's webhook behaviour (V18) can be exercised offline. The server runs on port 0 in a
thread. Nothing here needs Docker, and no test prints or stores the bearer token.
"""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
from mock_actions import MAX_BODY_BYTES, MockActionsServer, main

SENTINEL_TOKEN = "sentinel-actions-token-7f3a9c"  # noqa: S105 (a test double, not a credential)
ACTION_ID = "act.fixture.000001"
ACTOR_ID = "c7000000-0000-4000-8000-000000000002"


@dataclass(frozen=True)
class Reply:
    status: int
    payload: dict[str, Any] | None
    raw: bytes


@pytest.fixture
def server() -> Iterator[MockActionsServer]:
    srv = MockActionsServer(("127.0.0.1", 0), SENTINEL_TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def call(
    srv: MockActionsServer,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> Reply:
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        raw = response.read()
    finally:
        conn.close()
    payload = json.loads(raw) if raw else None
    return Reply(response.status, payload, raw)


def headers_for(
    key: str | None = ACTION_ID,
    authorization: str | None = f"Bearer {SENTINEL_TOKEN}",
) -> dict[str, str]:
    """Headers of an open-foundry webhook; None drops the header."""
    headers = {"Content-Type": "application/json"}
    if authorization is not None:
        headers["Authorization"] = authorization
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def action_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": 1,
        "of_action_id": ACTION_ID,
        "action_type": "HoldInvoice",
        "actor_id": ACTOR_ID,
        "target_type": "Invoice",
        "target_key": "inv.fixture.000001",
        "erp_name": "ACC-PINV-2018-00042",
        "params": {"reason": "Duplicate check before the payment run"},
    }
    payload.update(overrides)
    return payload


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8")


def post_action(
    srv: MockActionsServer,
    body: bytes,
    headers: dict[str, str] | None = None,
    action_type: str = "HoldInvoice",
) -> Reply:
    return call(srv, "POST", f"/actions/{action_type}", body, headers or headers_for())


def records(srv: MockActionsServer) -> list[dict[str, Any]]:
    reply = call(
        srv, "GET", "/_test/requests", headers={"Authorization": f"Bearer {SENTINEL_TOKEN}"}
    )
    assert reply.payload is not None
    requests: list[dict[str, Any]] = reply.payload["requests"]
    return requests


def set_mode(srv: MockActionsServer, mode: str) -> Reply:
    return call(
        srv,
        "PUT",
        "/_test/mode",
        json.dumps({"mode": mode}).encode(),
        {"Authorization": f"Bearer {SENTINEL_TOKEN}", "Content-Type": "application/json"},
    )


def test_accept_returns_202_and_records_the_request(server: MockActionsServer) -> None:
    body = encode(action_payload())
    reply = post_action(server, body)

    assert reply.status == 202
    assert reply.payload == {"status": "accepted", "of_action_id": ACTION_ID, "duplicate": False}
    (entry,) = records(server)
    assert entry["status"] == 202
    assert entry["path"] == "/actions/HoldInvoice"
    assert entry["action_type"] == "HoldInvoice"
    assert entry["auth_ok"] is True
    assert entry["idempotency_key"] == ACTION_ID
    assert entry["duplicate"] is False
    assert entry["content_type"] == "application/json"
    assert entry["raw_body"] == body.decode("utf-8")
    assert entry["body"] == action_payload()


def test_same_id_and_same_body_is_a_duplicate_answered_200(server: MockActionsServer) -> None:
    body = encode(action_payload())
    post_action(server, body)
    reply = post_action(server, body)

    assert reply.status == 200
    assert reply.payload == {"status": "accepted", "of_action_id": ACTION_ID, "duplicate": True}
    statuses = [(entry["status"], entry["duplicate"]) for entry in records(server)]
    assert statuses == [(202, False), (200, True)]


def test_same_id_with_another_body_is_id_reused_409(server: MockActionsServer) -> None:
    post_action(server, encode(action_payload()))
    other = encode(action_payload(params={"reason": "A different reason"}))
    reply = post_action(server, other)

    assert reply.status == 409
    assert reply.payload == {"status": "refused", "reason_code": "ID_REUSED"}


def test_refuse_mode_answers_409_and_does_not_remember_the_id(server: MockActionsServer) -> None:
    assert set_mode(server, "refuse").status == 204
    body = encode(action_payload())
    reply = post_action(server, body)

    assert reply.status == 409
    assert reply.payload == {"status": "refused", "reason_code": "REFUSED_BY_TEST"}

    assert set_mode(server, "accept").status == 204
    assert post_action(server, body).status == 202


def test_fail_mode_answers_503(server: MockActionsServer) -> None:
    assert set_mode(server, "fail").status == 204
    reply = post_action(server, encode(action_payload()))

    assert reply.status == 503
    assert reply.payload == {"status": "error", "reason_code": "TEST_FAILURE"}


@pytest.mark.parametrize(
    "authorization",
    ["Bearer not-the-token-xyz", None],
    ids=["wrong-token", "missing-token"],
)
def test_bad_token_is_401_recorded_without_the_secret(
    server: MockActionsServer, capsys: pytest.CaptureFixture[str], authorization: str | None
) -> None:
    reply = post_action(server, encode(action_payload()), headers_for(authorization=authorization))

    assert reply.status == 401
    assert reply.payload == {"status": "refused", "reason_code": "UNAUTHENTICATED"}
    (entry,) = records(server)
    assert entry["auth_ok"] is False
    assert entry["status"] == 401
    captured = capsys.readouterr()
    everything = json.dumps(records(server)) + captured.out + captured.err
    assert SENTINEL_TOKEN not in everything
    assert "not-the-token-xyz" not in everything


def test_unknown_action_type_is_404(server: MockActionsServer) -> None:
    reply = post_action(server, encode(action_payload()), action_type="DeleteEverything")

    assert reply.status == 404
    assert reply.payload == {"status": "refused", "reason_code": "UNKNOWN_ACTION_TYPE"}


def test_non_json_content_type_is_415(server: MockActionsServer) -> None:
    headers = headers_for()
    headers["Content-Type"] = "text/plain"
    reply = post_action(server, encode(action_payload()), headers)

    assert reply.status == 415
    assert reply.payload == {"status": "refused", "reason_code": "UNSUPPORTED_MEDIA_TYPE"}


def test_body_over_64_kib_is_413_and_not_stored(server: MockActionsServer) -> None:
    big = b" " * (MAX_BODY_BYTES + 1)
    reply = post_action(server, big)

    assert reply.status == 413
    assert reply.payload == {"status": "refused", "reason_code": "PAYLOAD_TOO_LARGE"}
    (entry,) = records(server)
    assert entry["raw_body"] == ""
    assert entry["body"] is None


@pytest.mark.parametrize(
    ("body", "headers", "field"),
    [
        (
            encode(action_payload(of_action_id=None)),
            headers_for(),
            "of_action_id",
        ),
        (
            encode(action_payload(of_action_id="act 1 with spaces")),
            headers_for(key="act 1 with spaces"),
            "of_action_id",
        ),
        (
            encode(action_payload(action_type="ReleaseInvoice")),
            headers_for(),
            "action_type",
        ),
        (
            encode({k: v for k, v in action_payload().items() if k != "actor_id"}),
            headers_for(),
            "actor_id",
        ),
        (encode(action_payload(target_key="   ")), headers_for(), "target_key"),
        (encode(action_payload(contract_version=2)), headers_for(), "contract_version"),
        (encode(action_payload(contract_version="1")), headers_for(), "contract_version"),
        (encode(action_payload(contract_version=True)), headers_for(), "contract_version"),
        (encode(action_payload()), headers_for(key="act.fixture.000002"), "Idempotency-Key"),
        (encode(action_payload()), headers_for(key=None), "Idempotency-Key"),
        (b"{not json", headers_for(), "body"),
        (b"[1, 2]", headers_for(), "body"),
    ],
    ids=[
        "missing-of_action_id",
        "id-with-spaces",
        "action-type-differs-from-path",
        "missing-actor_id",
        "blank-target_key",
        "contract-version-2",
        "contract-version-string",
        "contract-version-bool",
        "idempotency-key-differs",
        "idempotency-key-missing",
        "malformed-json",
        "json-array",
    ],
)
def test_invalid_requests_are_422_naming_the_field(
    server: MockActionsServer,
    body: bytes,
    headers: dict[str, str],
    field: str,
) -> None:
    reply = post_action(server, body, headers)

    assert reply.status == 422
    assert reply.payload == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": field,
    }


def test_get_on_an_action_path_is_405(server: MockActionsServer) -> None:
    reply = call(
        server,
        "GET",
        "/actions/HoldInvoice",
        headers={"Authorization": f"Bearer {SENTINEL_TOKEN}"},
    )

    assert reply.status == 405
    assert reply.payload == {"status": "refused", "reason_code": "METHOD_NOT_ALLOWED"}


def test_health_needs_no_bearer(server: MockActionsServer) -> None:
    reply = call(server, "GET", "/health")

    assert reply.status == 200
    assert reply.payload == {"status": "ok"}


def test_control_endpoints_need_the_bearer(server: MockActionsServer) -> None:
    assert call(server, "GET", "/_test/requests").status == 401
    assert call(server, "DELETE", "/_test/requests").status == 401
    assert call(server, "PUT", "/_test/mode", b'{"mode": "fail"}').status == 401
    no_bearer = {"Content-Type": "application/json"}
    assert call(server, "GET", "/_test/requests", headers=no_bearer).status == 401
    assert records(server) == []


def test_delete_clears_requests_and_the_dedupe_memory(server: MockActionsServer) -> None:
    body = encode(action_payload())
    post_action(server, body)
    cleared = call(
        server, "DELETE", "/_test/requests", headers={"Authorization": f"Bearer {SENTINEL_TOKEN}"}
    )

    assert cleared.status == 204
    assert records(server) == []
    reply = post_action(server, body)
    assert reply.status == 202
    assert reply.payload == {"status": "accepted", "of_action_id": ACTION_ID, "duplicate": False}


def test_mode_endpoint_accepts_known_modes_only(server: MockActionsServer) -> None:
    assert set_mode(server, "shout").status == 422
    assert set_mode(server, "fail").status == 204
    assert post_action(server, encode(action_payload())).status == 503


def test_log_line_has_status_but_no_headers_or_body(
    server: MockActionsServer, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    post_action(server, encode(action_payload()))
    printed = capsys.readouterr().out

    assert "POST /actions/HoldInvoice 202" in printed
    assert SENTINEL_TOKEN not in printed
    assert "contract_version" not in printed
    assert "Duplicate check" not in printed


def test_records_keep_header_names_not_values(server: MockActionsServer) -> None:
    headers = headers_for()
    headers["X-Trace"] = "zz-unique-trace-value"
    post_action(server, encode(action_payload()), headers)

    (entry,) = records(server)
    assert "x-trace" in entry["header_names"]
    assert entry["header_names"] == sorted(entry["header_names"])
    assert all(name == name.lower() for name in entry["header_names"])
    assert "zz-unique-trace-value" not in json.dumps(entry)


def test_records_have_increasing_seq_and_utc_timestamps(server: MockActionsServer) -> None:
    post_action(server, encode(action_payload()))
    post_action(
        server,
        encode(action_payload(of_action_id="act.fixture.000002")),
        headers_for(key="act.fixture.000002"),
    )

    first, second = records(server)
    assert second["seq"] > first["seq"]
    for entry in (first, second):
        stamp = datetime.fromisoformat(entry["received_at"])
        assert stamp.utcoffset() is not None


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_main_refuses_to_start_without_a_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("ACTIONS_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ACTIONS_TOKEN", value)

    assert main(["--port", "0"]) == 2
    assert "ACTIONS_TOKEN is not set" in capsys.readouterr().err
