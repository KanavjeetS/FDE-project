"""Task 8.4: JWT verification, JWKS cache and principal mapping (PHASE_8_PLAN D6).

Offline: a locally generated RSA key pair and a fake JWKS. No Keycloak is needed.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from ct_knowledge.auth import (
    AUDIENCE,
    AuthError,
    Claims,
    JwksCache,
    Scope,
    bearer_token,
    load_users,
    principal_rows,
    resolve_scope,
    verify_token,
)

ISSUER = "http://localhost:8080/realms/openfoundry"
REPO = Path(__file__).resolve().parents[2]
TEST_USERS = REPO / "infra/keycloak/ct-test-users.json"


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeFetch:
    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.calls = 0

    def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return self.document


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _jwks(key: rsa.RSAPrivateKey, kid: str = "kid-1") -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return {"keys": [jwk]}


def _claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "exp": now + 600,
        "iat": now,
        "aud": "account",
        "azp": AUDIENCE,
        "preferred_username": "ct-buyer",
        "realm_access": {"roles": ["buyer", "offline_access", "default-roles-openfoundry"]},
    }
    base.update(overrides)
    return base


def _sign(key: rsa.RSAPrivateKey, claims: dict[str, Any], kid: str = "kid-1") -> str:
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def _cache(key: rsa.RSAPrivateKey, clock: Clock | None = None) -> tuple[JwksCache, FakeFetch]:
    fetch = FakeFetch(_jwks(key))
    return JwksCache(fetch, clock=clock or Clock()), fetch


# Token verification --------------------------------------------------------------------------


def test_valid_token_yields_username_and_realm_roles(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    claims = verify_token(_sign(signing_key, _claims()), issuer=ISSUER, jwks=cache)
    assert claims.username == "ct-buyer"
    assert claims.roles == frozenset({"buyer"})


def test_audience_listed_in_aud_is_accepted(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(signing_key, _claims(aud=["account", AUDIENCE], azp="other"))
    assert verify_token(token, issuer=ISSUER, jwks=cache).username == "ct-buyer"


def test_token_for_another_client_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(signing_key, _claims(aud="account", azp="ct-other"))
    with pytest.raises(AuthError, match="another client"):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_expired_token_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(signing_key, _claims(exp=int(time.time()) - 300))
    with pytest.raises(AuthError, match="ExpiredSignatureError"):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_wrong_issuer_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(signing_key, _claims(iss="http://evil.example.test/realms/x"))
    with pytest.raises(AuthError):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_bad_signature_is_refused(
    signing_key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey
) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(other_key, _claims())
    with pytest.raises(AuthError):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_hs256_token_is_refused_by_algorithm_check(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    hs_key = "test-only-hmac-key-0123456789abcdef-0123456789"  # 32+ bytes, test only
    token = jwt.encode(_claims(), hs_key, algorithm="HS256", headers={"kid": "kid-1"})
    with pytest.raises(AuthError, match="algorithm"):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_unsigned_token_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = jwt.encode(_claims(), key=None, algorithm="none")
    with pytest.raises(AuthError):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_unknown_key_id_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    with pytest.raises(AuthError, match="unknown signing key"):
        verify_token(_sign(signing_key, _claims(), kid="kid-9"), issuer=ISSUER, jwks=cache)


@pytest.mark.parametrize("username", ["bad name!", "", 42])
def test_unusable_username_is_refused(signing_key: rsa.RSAPrivateKey, username: object) -> None:
    cache, _ = _cache(signing_key)
    token = _sign(signing_key, _claims(preferred_username=username))
    with pytest.raises(AuthError, match="username"):
        verify_token(token, issuer=ISSUER, jwks=cache)


def test_malformed_and_empty_tokens_are_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    with pytest.raises(AuthError, match="malformed"):
        verify_token("not-a-jwt", issuer=ISSUER, jwks=cache)
    with pytest.raises(AuthError, match="missing token"):
        verify_token("", issuer=ISSUER, jwks=cache)


def test_token_without_key_id_is_refused(signing_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache(signing_key)
    token = jwt.encode(_claims(), signing_key, algorithm="RS256")
    with pytest.raises(AuthError, match="key id"):
        verify_token(token, issuer=ISSUER, jwks=cache)


# JWKS cache ----------------------------------------------------------------------------------


def test_jwks_cache_reuses_keys_within_ttl(signing_key: rsa.RSAPrivateKey) -> None:
    clock = Clock()
    cache, fetch = _cache(signing_key, clock)
    verify_token(_sign(signing_key, _claims()), issuer=ISSUER, jwks=cache)
    clock.now += 599
    verify_token(_sign(signing_key, _claims()), issuer=ISSUER, jwks=cache)
    assert fetch.calls == 1


def test_jwks_cache_refetches_after_ttl(signing_key: rsa.RSAPrivateKey) -> None:
    clock = Clock()
    cache, fetch = _cache(signing_key, clock)
    verify_token(_sign(signing_key, _claims()), issuer=ISSUER, jwks=cache)
    clock.now += 601
    verify_token(_sign(signing_key, _claims()), issuer=ISSUER, jwks=cache)
    assert fetch.calls == 2


def test_unknown_kid_refetches_only_after_the_minimum_interval(
    signing_key: rsa.RSAPrivateKey,
) -> None:
    clock = Clock()
    cache, fetch = _cache(signing_key, clock)
    with pytest.raises(AuthError):
        cache.key("kid-9")
    assert fetch.calls == 1
    clock.now += 31
    with pytest.raises(AuthError):
        cache.key("kid-9")
    assert fetch.calls == 2


def test_jwks_skips_entries_that_are_not_rsa_keys(signing_key: rsa.RSAPrivateKey) -> None:
    document = _jwks(signing_key)
    document["keys"].append({"kty": "EC", "kid": "ec-1", "crv": "P-256"})
    document["keys"].append({"kty": "RSA", "n": "x", "e": "AQAB"})
    cache = JwksCache(FakeFetch(document), clock=Clock())
    assert cache.key("kid-1") is not None
    with pytest.raises(AuthError):
        cache.key("ec-1")


# Bearer header ------------------------------------------------------------------------------


def test_bearer_token_parses_the_authorization_header() -> None:
    assert bearer_token("Bearer abc.def.ghi") == "abc.def.ghi"
    assert bearer_token("bearer  tok ") == "tok"


@pytest.mark.parametrize("header", [None, "", "Basic abc", "Bearer", "Bearer   "])
def test_bearer_token_refuses_missing_or_malformed_headers(header: str | None) -> None:
    with pytest.raises(AuthError):
        bearer_token(header)


# Principal mapping ---------------------------------------------------------------------------


def test_resolve_scope_maps_user_roles_and_group_rows() -> None:
    claims = Claims(username="ct-buyer", roles=frozenset({"buyer"}))
    scope = resolve_scope(
        claims,
        ["group:procurement", "role:admin", "group:bad name", "user:ct-other"],
    )
    assert scope.username == "ct-buyer"
    assert scope.principals == frozenset({"user:ct-buyer", "role:buyer", "group:procurement"})


def test_scope_hash_is_sha256_of_sorted_principals() -> None:
    principals = frozenset({"user:ct-buyer", "role:buyer", "group:procurement"})
    scope = Scope(username="ct-buyer", principals=principals)
    expected = hashlib.sha256(",".join(sorted(principals)).encode("utf-8")).hexdigest()
    assert scope.hash() == expected
    assert len(scope.hash()) == 64


def test_scope_hash_refuses_an_empty_principal_set() -> None:
    with pytest.raises(ValueError, match="no principals"):
        Scope(username="nobody", principals=frozenset()).hash()


def test_principals_file_matches_the_keycloak_test_users() -> None:
    users = load_users()
    realm = json.loads(TEST_USERS.read_text(encoding="utf-8"))["users"]
    assert set(users) == {entry["username"] for entry in realm}
    for entry in realm:
        assert users[entry["username"]].roles == frozenset(entry.get("realmRoles") or [])


def test_nobody_has_no_groups_and_no_roles() -> None:
    nobody = load_users()["ct-nobody"]
    assert nobody.groups == frozenset()
    assert nobody.roles == frozenset()


def test_principal_rows_are_group_rows_in_the_kl_format() -> None:
    rows = principal_rows(load_users())
    assert rows
    for username, principal in rows:
        assert username.startswith("ct-")
        assert principal.startswith("group:")
    assert ("ct-analyst", "group:legal") in rows
    assert all(not principal.startswith("role:") for _, principal in rows)


def test_load_users_rejects_an_unknown_group(tmp_path: Path) -> None:
    path = tmp_path / "principals.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "groups": ["finance"],
                "users": {"ct-x": {"roles": [], "groups": ["secret"]}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown group"):
        load_users(path)
