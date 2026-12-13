"""Live check of the P2P OpenFGA relations, the user-to-organisation tuples and the test tokens.

Phase 2, task 2.13 (spec row 7). It needs `make up-foundry` (OpenFGA, Keycloak and api-gateway
with the p2p model pushed) and `make foundry-auth` (test users, roles and user tuples converged).
The name contains `openfoundry`, so CI skips it under ADR-9; `make test-py` does not collect
tests/smoke.

Setup writes org tuples for four throwaway keys, and teardown deletes only the tuples this run
wrote. Nothing here prints a token, a password or a secret: assertion messages name users,
relations and claims only.
"""

from __future__ import annotations

import base64
import http.client
import json
import urllib.parse
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
USERS_FILE = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"
REALM = "openfoundry"
UPSTREAM_CLIENT = "openfoundry"
AUDIENCE = "openfoundry"
TENANT = "ct"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
JSON_HEADERS = {"Content-Type": "application/json"}
FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded"}

# Relations each test user holds on the test objects (spec 1.2 table; D6: admin holds no can_*).
ALLOWED: dict[str, frozenset[str]] = {
    "ct-buyer": frozenset({"viewer", "can_raise_po", "can_query"}),
    "ct-ap-clerk": frozenset({"viewer", "can_hold", "can_query"}),
    "ct-ap-manager": frozenset({"viewer", "can_hold", "can_release"}),
    "ct-ap-manager-2": frozenset({"viewer", "can_hold", "can_release"}),
    "ct-approver": frozenset({"viewer", "can_approve"}),
    "ct-analyst": frozenset({"viewer"}),
    "ct-admin": frozenset({"viewer"}),
    "ct-nobody": frozenset(),
    "ct-fga-only": frozenset({"viewer", "can_hold", "can_query"}),
}

# Relation and object type pairs checked for every user.
CHECKS: tuple[tuple[str, str], ...] = (
    ("viewer", "invoice"),
    ("viewer", "supplier"),
    ("viewer", "purchase_order"),
    ("viewer", "employee"),
    ("can_hold", "invoice"),
    ("can_release", "invoice"),
    ("can_raise_po", "supplier"),
    ("can_query", "supplier"),
    ("can_approve", "purchase_order"),
)

# One throwaway object per type; setup writes its org tuple.
ORG_KEYS: dict[str, str] = {
    "invoice": "invoice.fgatest.000001",
    "supplier": "supplier.fgatest.000001",
    "purchase_order": "purchase_order.fgatest.000001",
    "employee": "employee.fgatest.000001",
}

# Same types with no org tuple at all: no user may read these.
ORPHAN_KEYS: dict[str, str] = {
    "invoice": "invoice.fgatest.orphan",
    "supplier": "supplier.fgatest.orphan",
    "purchase_order": "purchase_order.fgatest.orphan",
}


@dataclass(frozen=True)
class FixtureUser:
    username: str
    user_id: str
    realm_roles: frozenset[str]
    password_env: str


@dataclass(frozen=True)
class Stack:
    fga: str  # OpenFGA store URL, e.g. http://localhost:8280/stores/<id>
    keycloak_token_url: str
    org: str  # first id in CT_ORG_IDS; the org tuples point at organization:<org>


def _load_users() -> tuple[FixtureUser, ...]:
    data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    return tuple(
        FixtureUser(
            username=str(raw["username"]),
            user_id=str(raw["id"]),
            realm_roles=frozenset(str(role) for role in raw["realmRoles"]),
            password_env=str(raw["passwordEnv"]),
        )
        for raw in data["users"]
    )


USERS = _load_users()
USERNAMES = [user.username for user in USERS]
USER_BY_NAME = {user.username: user for user in USERS}


def _http(
    method: str, url: str, *, headers: Mapping[str, str], body: str | None = None
) -> tuple[int, bytes]:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
        raise ValueError("the live FGA test calls local http services only")
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=30)
    try:
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        conn.request(method, path, body=body, headers=dict(headers))
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _jwt_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AssertionError("access token is not a JWT")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        raise AssertionError("access token payload is not JSON") from None
    if not isinstance(decoded, dict):
        raise AssertionError("access token payload is not a JSON object")
    return decoded


def _access_token(raw: bytes) -> str:
    try:
        access = json.loads(raw)["access_token"]
    except (ValueError, KeyError, TypeError):
        raise AssertionError("token response has no access_token") from None
    if not isinstance(access, str):
        raise AssertionError("token response has no access_token")
    return access


def _fga(stack: Stack, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    status, raw = _http(
        "POST", f"{stack.fga}/{action}", headers=JSON_HEADERS, body=json.dumps(payload)
    )
    if status != 200:
        raise AssertionError(f"OpenFGA {action} returned HTTP {status}")
    decoded: dict[str, Any] = json.loads(raw)
    return decoded


def _read_tuples(stack: Stack, tuple_key: Mapping[str, str]) -> list[Any]:
    return list(_fga(stack, "read", {"tuple_key": dict(tuple_key)}).get("tuples", []))


def _allowed(stack: Stack, sub: str, relation: str, object_type: str, key: str) -> bool:
    check = {
        "user": f"user:{sub}",
        "relation": relation,
        "object": f"{object_type}:{key}",
    }
    return _fga(stack, "check", {"tuple_key": check})["allowed"] is True


@pytest.fixture(scope="module")
def stack(settings: dict[str, str]) -> Stack:
    store = settings.get("OPENFGA_STORE_ID", "")
    if not store:
        pytest.fail("OPENFGA_STORE_ID is not set: run make up-foundry first")
    org_ids = [item.strip() for item in settings.get("CT_ORG_IDS", "").split(",") if item.strip()]
    if not org_ids:
        pytest.fail("CT_ORG_IDS is not set: run make env")
    openfga_url = settings.get("OPENFGA_URL", "http://localhost:8280").rstrip("/")
    keycloak_port = settings.get("KEYCLOAK_PORT", "8180")
    return Stack(
        fga=f"{openfga_url}/stores/{store}",
        keycloak_token_url=(
            f"http://localhost:{keycloak_port}/auth/realms/{REALM}/protocol/openid-connect/token"
        ),
        org=org_ids[0],
    )


@pytest.fixture(scope="module")
def claims_by_user(settings: dict[str, str], stack: Stack) -> dict[str, dict[str, Any]]:
    """Password grant for every test user; keeps only the decoded claims."""
    claims: dict[str, dict[str, Any]] = {}
    for user in USERS:
        password = settings.get(user.password_env, "")
        if not password:
            pytest.fail(f"{user.password_env} is not set: run make env")
        form = urllib.parse.urlencode(
            {
                "grant_type": "password",
                "client_id": UPSTREAM_CLIENT,
                "username": user.username,
                "password": password,
            }
        )
        status, raw = _http("POST", stack.keycloak_token_url, headers=FORM_HEADERS, body=form)
        if status != 200:
            pytest.fail(f"password grant for {user.username} returned HTTP {status}")
        claims[user.username] = _jwt_claims(_access_token(raw))
    return claims


@pytest.fixture(scope="module")
def org_tuples(stack: Stack) -> Iterator[None]:
    """Org tuples for the throwaway keys; teardown deletes exactly the ones this run wrote."""
    created: list[dict[str, str]] = []
    try:
        for object_type, key in ORG_KEYS.items():
            org_tuple = {
                "user": f"organization:{stack.org}",
                "relation": "org",
                "object": f"{object_type}:{key}",
            }
            if not _read_tuples(stack, org_tuple):
                _fga(stack, "write", {"writes": {"tuple_keys": [org_tuple]}})
                created.append(org_tuple)
        yield
    finally:
        if created:
            _fga(stack, "write", {"deletes": {"tuple_keys": created}})


def test_openfoundry_users_file_matches_expectations() -> None:
    assert set(USERNAMES) == set(ALLOWED), "ct-test-users.json and ALLOWED name different users"


@pytest.mark.parametrize("username", USERNAMES)
def test_openfoundry_token_claims(username: str, claims_by_user: dict[str, dict[str, Any]]) -> None:
    user = USER_BY_NAME[username]
    claims = claims_by_user[username]
    assert claims.get("sub") == user.user_id, f"{username}: sub is not the fixed test id"
    assert claims.get("tenant_id") == TENANT, f"{username}: tenant_id claim is not {TENANT!r}"
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    assert AUDIENCE in audiences, f"{username}: aud does not include {AUDIENCE!r}"
    raw_roles = claims.get("roles") or []
    actual_roles = set(raw_roles) if isinstance(raw_roles, list) else {str(raw_roles)}
    assert actual_roles == set(user.realm_roles), (
        f"{username}: roles claim {sorted(actual_roles)} != {sorted(user.realm_roles)}"
    )


@pytest.mark.parametrize("username", USERNAMES)
@pytest.mark.parametrize(("relation", "object_type"), CHECKS)
def test_openfoundry_fga_check(
    username: str,
    relation: str,
    object_type: str,
    stack: Stack,
    claims_by_user: dict[str, dict[str, Any]],
    org_tuples: None,
) -> None:
    sub = claims_by_user[username]["sub"]
    expected = relation in ALLOWED[username]
    actual = _allowed(stack, sub, relation, object_type, ORG_KEYS[object_type])
    assert actual == expected, (
        f"{username} {relation} on {object_type}: expected {expected}, got {actual}"
    )


def test_openfoundry_orphans_have_no_org_tuple(stack: Stack) -> None:
    for object_type, key in ORPHAN_KEYS.items():
        found = _read_tuples(stack, {"relation": "org", "object": f"{object_type}:{key}"})
        assert not found, f"{object_type}:{key} already has an org tuple"


@pytest.mark.parametrize("username", USERNAMES)
def test_openfoundry_fga_orphan_unreadable(
    username: str, stack: Stack, claims_by_user: dict[str, dict[str, Any]]
) -> None:
    sub = claims_by_user[username]["sub"]
    granted = [
        f"{relation} on {object_type}"
        for relation, object_type in CHECKS
        if object_type in ORPHAN_KEYS
        and _allowed(stack, sub, relation, object_type, ORPHAN_KEYS[object_type])
    ]
    assert not granted, f"{username} can read an object with no org tuple: {', '.join(granted)}"
