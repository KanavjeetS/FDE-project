"""G8.3 (d) and the MCP gate: the live server refuses what it must, and audits each refusal.

Refused live with HTTP 401 and a kl.query_log row with outcome denied: no Authorization header, a
non-bearer scheme, a token signed with another RSA key under the realm's key id, and an HS256 token.
Wrong audience (a token for another client) and expired tokens need a realm-signed token that this
stack cannot mint on demand (the only direct-grant client is ct-kl), so those two skip live; the
same
cases run offline against the realm key in knowledge/tests/test_kl_auth.py.
"""

from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from gate8.support import count_at_least, db_now

BUYER = "ct-buyer"
TOOLS_LIST = {"jsonrpc": "2.0", "id": 0, "method": "tools/list"}


def _denied_since(owner_conn: Any, since: Any) -> int:
    """Denied rows since the window opened; waits for the row the server writes after its reply."""
    return count_at_least(
        owner_conn,
        "SELECT count(*) FROM kl.query_log WHERE outcome = 'denied' AND logged_at >= %s",
        (since,),
        1,
    )


def _signed_claims(gateway: Any) -> tuple[dict[str, Any], str]:
    """The claims and key id of a real ct-buyer token, to forge variants of it."""
    real = gateway.token(BUYER)
    kid = str(jwt.get_unverified_header(real)["kid"])
    claims = jwt.decode(real, options={"verify_signature": False})
    claims["exp"] = int(time.time()) + 300
    return claims, kid


def test_a_request_with_no_token_is_refused_with_401_and_audited(
    gateway: Any, owner_conn: Any
) -> None:
    since = db_now(owner_conn)

    status, _ = gateway.post(None, TOOLS_LIST)

    assert status == 401, "a request with no Authorization header must be refused"
    assert _denied_since(owner_conn, since) >= 1, "the refusal has no kl.query_log row"


def test_a_non_bearer_scheme_is_refused_with_401(gateway: Any, owner_conn: Any) -> None:
    since = db_now(owner_conn)
    token = gateway.token(BUYER)

    status, _ = gateway.post(token, TOOLS_LIST, scheme="Basic")

    assert status == 401, "only a Bearer token is accepted"
    assert _denied_since(owner_conn, since) >= 1


def test_a_token_with_a_bad_signature_is_refused_with_401(gateway: Any, owner_conn: Any) -> None:
    since = db_now(owner_conn)
    claims, kid = _signed_claims(gateway)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims, other_key, algorithm="RS256", headers={"kid": kid})

    status, _ = gateway.post(forged, TOOLS_LIST)

    assert status == 401, "a token signed with another key must be refused"
    assert _denied_since(owner_conn, since) >= 1


def test_an_hs256_token_under_the_realm_key_id_is_refused_with_401(
    gateway: Any, owner_conn: Any
) -> None:
    since = db_now(owner_conn)
    claims, kid = _signed_claims(gateway)
    forged = jwt.encode(
        claims,
        "a-shared-secret-that-is-long-enough-to-sign",
        algorithm="HS256",
        headers={"kid": kid},
    )

    status, _ = gateway.post(forged, TOOLS_LIST)

    assert status == 401, "HS256 must be refused whatever the key id says"
    assert _denied_since(owner_conn, since) >= 1


def test_a_real_token_is_accepted_so_the_refusals_above_mean_something(gateway: Any) -> None:
    status, body = gateway.post(gateway.token(BUYER), TOOLS_LIST)

    assert status == 200, "positive control: the real ct-buyer token must be accepted"
    assert len(body["result"]["tools"]) == 6


@pytest.mark.skip(
    reason="needs a realm-signed token for another client; the openfoundry realm has no second "
    "direct-grant client to mint one. Offline: "
    "knowledge/tests/test_kl_auth.py::test_token_for_another_client_is_refused"
)
def test_a_token_for_another_audience_is_refused_with_401() -> None:  # pragma: no cover
    raise AssertionError("not run live")


@pytest.mark.skip(
    reason="needs a realm-signed token with a past exp; Keycloak issues none on demand. Offline: "
    "knowledge/tests/test_kl_auth.py::test_expired_token_is_refused"
)
def test_an_expired_token_is_refused_with_401() -> None:  # pragma: no cover
    raise AssertionError("not run live")
