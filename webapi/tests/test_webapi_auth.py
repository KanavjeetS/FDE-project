"""The session cookie: HMAC-signed, 8 h, tamper and expiry refused; the CSRF token is random."""

from __future__ import annotations

import base64
import json
from decimal import Decimal

import pytest

from ct_webapi import auth
from ct_webapi.auth import SessionUser

SECRET = b"a" * 64
NOW = 1_800_000_000


def _user(**overrides: object) -> SessionUser:
    base: dict[str, object] = {
        "user_code": "mia.manager",
        "roles": frozenset({"AP_MANAGER"}),
        "limit_eur": Decimal("25000.00"),
        "csrf": "csrf-token-for-test",
    }
    base.update(overrides)
    return SessionUser(**base)  # type: ignore[arg-type]


def test_a_token_round_trips_the_user_and_its_csrf() -> None:
    token = auth.issue_token(SECRET, _user(), now=NOW)
    back = auth.read_token(SECRET, token, now=NOW + 60)
    assert back == _user()


def test_a_user_without_a_limit_round_trips_as_none() -> None:
    token = auth.issue_token(SECRET, _user(limit_eur=None, roles=frozenset()), now=NOW)
    back = auth.read_token(SECRET, token, now=NOW)
    assert back is not None
    assert back.limit_eur is None
    assert back.roles == frozenset()


def test_the_session_lasts_eight_hours() -> None:
    assert auth.SESSION_SECONDS == 8 * 3600
    token = auth.issue_token(SECRET, _user(), now=NOW)
    assert auth.read_token(SECRET, token, now=NOW + 8 * 3600 - 1) is not None
    assert auth.read_token(SECRET, token, now=NOW + 8 * 3600) is None


def test_a_wrong_secret_is_refused() -> None:
    token = auth.issue_token(SECRET, _user(), now=NOW)
    assert auth.read_token(b"b" * 64, token, now=NOW) is None


def test_a_changed_payload_is_refused() -> None:
    token = auth.issue_token(SECRET, _user(), now=NOW)
    body, _, signature = token.partition(".")
    data = json.loads(_unb64(body))
    data["r"] = ["AP_CLERK", "AP_MANAGER"]  # a privilege the signature does not cover
    forged = _b64(json.dumps(data).encode()) + "." + signature
    assert auth.read_token(SECRET, forged, now=NOW) is None


@pytest.mark.parametrize(
    "value",
    ["", "no-dot", ".", "a.b.c", "!!!.???", "e30.", ".e30"],
)
def test_garbage_is_refused(value: str) -> None:
    assert auth.read_token(SECRET, value, now=NOW) is None


def test_an_unknown_role_in_a_correctly_signed_token_is_refused() -> None:
    payload = {"u": "x.y", "r": ["ROOT"], "l": None, "c": "c", "x": NOW + 10}
    token = _signed(payload)
    assert auth.read_token(SECRET, token, now=NOW) is None


@pytest.mark.parametrize(
    "field_changes",
    [
        {"u": 5},
        {"u": "Bad Name"},
        {"l": "not-a-number"},
        {"c": ""},
        {"x": "later"},
        {"r": "AP_MANAGER"},
    ],
)
def test_a_badly_typed_field_in_a_signed_token_is_refused(field_changes: dict[str, object]) -> None:
    payload: dict[str, object] = {
        "u": "mia.manager",
        "r": ["AP_MANAGER"],
        "l": "1.00",
        "c": "c",
        "x": NOW + 10,
    }
    payload.update(field_changes)
    assert auth.read_token(SECRET, _signed(payload), now=NOW) is None


def test_the_csrf_token_is_random_and_url_safe() -> None:
    first, second = auth.new_csrf(), auth.new_csrf()
    assert first != second
    assert len(first) >= 40
    assert all(ch.isalnum() or ch in "-_" for ch in first)


def test_the_cookie_name_is_ct_session_and_the_csrf_header_is_fixed() -> None:
    assert auth.SESSION_COOKIE == "ct_session"
    assert auth.CSRF_HEADER == "X-CT-CSRF"


def test_csrf_matches_only_the_session_value() -> None:
    assert auth.csrf_matches(_user(), "csrf-token-for-test") is True
    assert auth.csrf_matches(_user(), "other") is False
    assert auth.csrf_matches(_user(), None) is False


def _signed(payload: dict[str, object]) -> str:
    """A token signed with SECRET, whatever the payload says (to test the field checks)."""
    import hashlib
    import hmac

    body = _b64(json.dumps(payload).encode())
    sig = _b64(hmac.new(SECRET, body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
