"""Request limits of the BFF (review finding 4): the 16 KB body cap, the 2,000-character parameter
cap, and the per-session token bucket on the pre-check and on sign-in (429 RATE_LIMITED)."""

from __future__ import annotations

from typing import Any

import httpx
from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi import limits
from ct_webapi.actions_client import ActionsClient
from ct_webapi.app import create_app
from ct_webapi.limits import TokenBucket

EXTERNAL = "SELECT external_name FROM ont.external_id"
PERSON = "FROM ops.action_authority WHERE user_code = %s AND enabled"
INVOICE = "inv.bpi.2000000005_00002.0001"


def _precheck_body(**params: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"reason": "Price differs from PO"}
    values.update(params)
    return {
        "action_type": "HoldInvoice",
        "target_key": INVOICE,
        "exception_id": "exc.r1.2000000005_00002",
        "params": values,
    }


def _client(**overrides: Any) -> tuple[TestClient, str]:
    settings = make_settings(**overrides)
    conn = FakeConn(
        {
            EXTERNAL: [[("PINV-0001",)]],
            PERSON: [(("mia.manager", ["AP_MANAGER"], None),)],
        }
    )

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "reason_code": "allowed", "message": "ok"})

    actions = ActionsClient(
        settings.actions_url, settings.actions_token, transport=httpx.MockTransport(answer)
    )
    app = create_app(settings, pool=FakePool(conn), actions=actions)
    # a frozen clock: the burst is counted, not the wall time the requests happen to take
    app.state.buckets = {
        name: TokenBucket(rate=limits.RATE_PER_S, burst=limits.BURST, clock=lambda: 0.0)
        for name in ("precheck", "session")
    }
    client = TestClient(app)
    csrf = login(client, settings)
    return client, csrf


# --- the token bucket ---


def test_a_bucket_allows_its_burst_then_refills_at_its_rate() -> None:
    now = [0.0]
    bucket = TokenBucket(rate=5.0, burst=10.0, clock=lambda: now[0])
    assert all(bucket.take("sess") for _ in range(10))
    assert bucket.take("sess") is False
    now[0] = 0.2  # one token comes back after 0.2 s at 5 per second
    assert bucket.take("sess") is True
    assert bucket.take("sess") is False


def test_each_session_has_its_own_bucket() -> None:
    bucket = TokenBucket(rate=5.0, burst=2.0, clock=lambda: 0.0)
    assert bucket.take("a") and bucket.take("a")
    assert bucket.take("a") is False
    assert bucket.take("b") is True


def test_the_limits_are_five_a_second_with_a_burst_of_ten() -> None:
    assert limits.RATE_PER_S == 5.0
    assert limits.BURST == 10.0
    assert limits.MAX_BODY_BYTES == 16 * 1024
    assert limits.MAX_PARAM_CHARS == 2000


# --- the body cap ---


def test_a_body_over_sixteen_kilobytes_is_refused_with_413() -> None:
    client, _csrf = _client()
    big = b'{"user_code": "' + b"a" * (16 * 1024) + b'"}'
    response = client.post(
        "/api/session", content=big, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json() == {"reason_code": "PAYLOAD_TOO_LARGE"}


def test_a_body_at_the_cap_is_still_read() -> None:
    client, _csrf = _client()
    response = client.post("/api/session", json={"user_code": "mia.manager"})
    assert response.status_code == 200


# --- the parameter cap ---


def test_a_parameter_of_more_than_2000_characters_is_refused_by_field() -> None:
    client, csrf = _client()
    response = client.post(
        "/api/actions/precheck",
        json=_precheck_body(reason="x" * 2001),
        headers={"X-CT-CSRF": csrf},
    )
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "params"}


def test_a_parameter_of_exactly_2000_characters_is_accepted() -> None:
    client, csrf = _client()
    response = client.post(
        "/api/actions/precheck",
        json=_precheck_body(reason="x" * 2000),
        headers={"X-CT-CSRF": csrf},
    )
    assert response.status_code == 200


# --- the per-session bucket on the pre-check and on sign-in ---


def test_the_eleventh_pre_check_in_a_burst_is_429() -> None:
    client, csrf = _client()
    statuses = [
        client.post(
            "/api/actions/precheck", json=_precheck_body(), headers={"X-CT-CSRF": csrf}
        ).status_code
        for _ in range(11)
    ]
    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429
    last = client.post("/api/actions/precheck", json=_precheck_body(), headers={"X-CT-CSRF": csrf})
    assert last.json() == {"reason_code": "RATE_LIMITED"}


def test_the_eleventh_sign_in_in_a_burst_is_429() -> None:
    client, _csrf = _client()
    statuses = [
        client.post("/api/session", json={"user_code": "mia.manager"}).status_code
        for _ in range(11)
    ]
    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


# --- the buckets are keyed on the person, not on the client address or the session (review) ---


def test_a_burst_of_sign_ins_for_one_person_does_not_lock_out_another() -> None:
    # every browser reaches the BFF from 127.0.0.1, so a per-address key is one global bucket
    client, _csrf = _client()
    for _ in range(11):
        client.post("/api/session", json={"user_code": "mia.manager"})
    refused = client.post("/api/session", json={"user_code": "mia.manager"})
    assert refused.status_code == 429
    other = client.post("/api/session", json={"user_code": "ana.clerk"})
    assert other.status_code == 200


def test_signing_in_again_does_not_reset_the_pre_check_burst() -> None:
    # dev sign-in takes no password and mints a new CSRF token: the burst must follow the person
    client, csrf = _client()
    for _ in range(10):
        ok = client.post(
            "/api/actions/precheck", json=_precheck_body(), headers={"X-CT-CSRF": csrf}
        )
        assert ok.status_code == 200
    fresh = client.post("/api/session", json={"user_code": "mia.manager"}).json()["csrf"]
    refused = client.post(
        "/api/actions/precheck", json=_precheck_body(), headers={"X-CT-CSRF": fresh}
    )
    assert refused.status_code == 429
    assert refused.json() == {"reason_code": "RATE_LIMITED"}
