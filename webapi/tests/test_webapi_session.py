"""Session routes: user list, dev sign-in with a signed cookie, session read and sign-out."""

from __future__ import annotations

import time
from typing import Any

import pytest
from webapi_support import FakeConn, FakePool, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi import auth
from ct_webapi.app import create_app

USERS = [("ana.clerk", ["AP_CLERK"]), ("mia.manager", ["AP_MANAGER"])]
PERSON = {"mia.manager": (("mia.manager", ["AP_MANAGER"], "25000.00"),)}


def _client(answers: dict[str, Any] | None = None) -> tuple[TestClient, FakeConn]:
    base: dict[str, Any] = {
        "FROM ops.action_authority WHERE enabled": [USERS],
        "FROM ops.action_authority WHERE user_code = %s AND enabled": [
            (("mia.manager", ["AP_MANAGER"], "25000.00"),)
        ],
    }
    base.update(answers or {})
    conn = FakeConn(base)
    app = create_app(make_settings(), pool=FakePool(conn))
    return TestClient(app), conn


def _sign_in(client: TestClient, user: str = "mia.manager") -> dict[str, Any]:
    response = client.post("/api/session", json={"user_code": user})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_user_list_is_the_enabled_persons_with_roles() -> None:
    client, _ = _client()
    response = client.get("/api/users")
    assert response.status_code == 200
    assert response.json() == [
        {"user_code": "ana.clerk", "roles": ["AP_CLERK"]},
        {"user_code": "mia.manager", "roles": ["AP_MANAGER"]},
    ]


def test_sign_in_sets_a_signed_http_only_strict_cookie_and_returns_the_session() -> None:
    client, _ = _client()
    body = _sign_in(client)
    assert body["user_code"] == "mia.manager"
    assert body["roles"] == ["AP_MANAGER"]
    assert body["limit_eur"] == "25000.00"
    assert body["clock_admin"] is True
    assert len(body["csrf"]) >= 40
    cookie = client.cookies.get(auth.SESSION_COOKIE)
    assert cookie is not None
    set_cookie = client.post("/api/session", json={"user_code": "mia.manager"}).headers[
        "set-cookie"
    ]
    assert "HttpOnly" in set_cookie
    assert "samesite=strict" in set_cookie.lower()
    assert "Max-Age=28800" in set_cookie


def test_the_cookie_carries_no_secret_in_clear() -> None:
    client, _ = _client()
    _sign_in(client)
    cookie = client.cookies.get(auth.SESSION_COOKIE)
    assert cookie is not None
    assert "mia.manager" not in cookie  # the payload is signed and encoded, the name is not shown
    assert client.get("/api/session").json()["user_code"] == "mia.manager"


def test_an_unknown_or_disabled_person_cannot_sign_in() -> None:
    client, _ = _client({"FROM ops.action_authority WHERE user_code = %s AND enabled": [()]})
    response = client.post("/api/session", json={"user_code": "nora.norole"})
    assert response.status_code == 401
    assert response.json() == {"reason_code": "UNKNOWN_PERSON"}


@pytest.mark.parametrize("bad", ["Mia.Manager", "x y", "", "a" * 70, "1start"])
def test_a_malformed_user_code_is_refused_by_field(bad: str) -> None:
    client, _ = _client()
    response = client.post("/api/session", json={"user_code": bad})
    assert response.status_code == 422
    assert response.json()["reason_code"] == "INVALID_REQUEST"
    assert response.json()["field"] == "user_code"


def test_a_body_that_is_not_json_is_an_invalid_request() -> None:
    client, _ = _client()
    response = client.post(
        "/api/session", content=b"not json", headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["reason_code"] == "INVALID_REQUEST"


def test_the_session_read_needs_a_cookie() -> None:
    client, _ = _client()
    response = client.get("/api/session")
    assert response.status_code == 401
    assert response.json() == {"reason_code": "UNAUTHENTICATED"}


def test_the_session_read_gives_the_csrf_token_of_the_cookie() -> None:
    client, _ = _client()
    signed = _sign_in(client)
    response = client.get("/api/session")
    assert response.status_code == 200
    assert response.json()["csrf"] == signed["csrf"]


def test_a_forged_cookie_is_refused() -> None:
    client, _ = _client()
    client.cookies.set(auth.SESSION_COOKIE, "eyJ1IjoibWlhLm1hbmFnZXIifQ.forged")
    assert client.get("/api/session").status_code == 401


def test_an_expired_cookie_is_refused() -> None:
    settings = make_settings()
    past = int(time.time()) - auth.SESSION_SECONDS - 10
    token = auth.issue_token(
        settings.session_secret,
        auth.SessionUser("mia.manager", frozenset({"AP_MANAGER"}), None, "c" * 43),
        now=past,
    )
    client, _ = _client()
    client.cookies.set(auth.SESSION_COOKIE, token)
    assert client.get("/api/session").status_code == 401


def test_sign_out_needs_the_csrf_token() -> None:
    client, _ = _client()
    _sign_in(client)
    response = client.delete("/api/session")
    assert response.status_code == 403
    assert response.json() == {"reason_code": "CSRF_FAILED"}
    wrong = client.delete("/api/session", headers={"X-CT-CSRF": "nope"})
    assert wrong.status_code == 403


def test_sign_out_with_the_csrf_token_clears_the_cookie() -> None:
    client, _ = _client()
    csrf = _sign_in(client)["csrf"]
    response = client.delete("/api/session", headers={"X-CT-CSRF": csrf})
    assert response.status_code == 204
    assert "ct_session" in response.headers["set-cookie"]
    assert client.get("/api/session").status_code == 401


def test_sign_out_without_a_session_is_unauthenticated() -> None:
    client, _ = _client()
    response = client.delete("/api/session", headers={"X-CT-CSRF": "x"})
    assert response.status_code == 401


def test_a_clerk_is_not_a_clock_admin_even_with_the_same_name_list() -> None:
    client, _ = _client(
        {
            "FROM ops.action_authority WHERE user_code = %s AND enabled": [
                (("ana.clerk", ["AP_CLERK"], "5000.00"),)
            ]
        }
    )
    body = client.post("/api/session", json={"user_code": "ana.clerk"}).json()
    assert body["clock_admin"] is False
    assert body["limit_eur"] == "5000.00"


# --- the Secure cookie flag (review finding 7, LOW) ---


def test_the_cookie_gets_the_secure_flag_only_when_it_is_configured() -> None:
    conn = FakeConn(
        {
            "FROM ops.action_authority WHERE user_code = %s AND enabled": [
                (("mia.manager", ["AP_MANAGER"], None),)
            ]
        }
    )
    plain = TestClient(create_app(make_settings(), pool=FakePool(conn)))
    secure = TestClient(create_app(make_settings(cookie_secure=True), pool=FakePool(conn)))
    plain_flags = _cookie_flags(plain.post("/api/session", json={"user_code": "mia.manager"}))
    secure_flags = _cookie_flags(secure.post("/api/session", json={"user_code": "mia.manager"}))
    assert "secure" not in plain_flags
    assert "secure" in secure_flags
    assert "httponly" in secure_flags


def _cookie_flags(response: Any) -> list[str]:
    header = response.headers["set-cookie"]
    return [part.strip().lower() for part in header.split(";")]


def test_a_cookie_copied_before_sign_out_is_refused_after_it() -> None:
    # sign-out must end the session on the server too, not only delete the browser's cookie
    client, _ = _client()
    csrf = _sign_in(client)["csrf"]
    copied = client.cookies.get(auth.SESSION_COOKIE)
    assert copied is not None
    assert client.delete("/api/session", headers={"X-CT-CSRF": csrf}).status_code == 204
    client.cookies.set(auth.SESSION_COOKIE, copied)
    assert client.get("/api/session").status_code == 401
    assert client.get("/api/events").status_code == 401
