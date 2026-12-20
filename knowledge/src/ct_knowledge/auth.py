"""Authentication for the knowledge MCP server (PHASE_8_PLAN D6, task 8.4).

The server accepts only a Keycloak access token (realm openfoundry) in the Authorization header.
It verifies RS256 against the realm JWKS (cached 10 minutes), the issuer, the expiry, and the
audience or authorised party `ct-kl`. The identity is `preferred_username`. Principals are
`user:<name>`, `role:<realm role>` from the token, and `group:*` rows from kl.user_principal.

Nothing here talks to the network: the JWKS arrives through a callable, so tests use a local key.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import jwt

AUDIENCE: Final = "ct-kl"
ALGORITHM: Final = "RS256"
JWKS_TTL_SECONDS: Final = 600.0
UNKNOWN_KID_MIN_INTERVAL: Final = 30.0
LEEWAY_SECONDS: Final = 30
CONFIG_DIR: Final = Path(__file__).resolve().parents[2] / "config"
PRINCIPALS_PATH: Final = CONFIG_DIR / "principals.json"

PRINCIPAL_RE: Final = re.compile(r"^(user|role|group):[A-Za-z0-9._@-]+$")
USERNAME_RE: Final = re.compile(r"^[A-Za-z0-9._@-]{1,100}$")
ROLE_RE: Final = re.compile(r"^[A-Za-z0-9._@-]{1,100}$")
GROUP_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
IGNORED_ROLES: Final = frozenset({"offline_access", "uma_authorization"})
# The ontology views (kl.v_supplier and kl.v_invoice) show rows only to these roles (D5).
ONTOLOGY_ROLES: Final = frozenset(
    {"analyst", "ap_clerk", "ap_manager", "buyer", "approver", "admin"}
)


class AuthError(Exception):
    """The request has no usable identity. The HTTP layer answers 401."""


@dataclass(frozen=True)
class Scope:
    """Who is asking: the username and every principal the transaction may read with (D6)."""

    username: str
    principals: frozenset[str]

    def hash(self) -> str:
        """sha256 hex of the sorted principals joined by a comma (D9, the kl.answer_cache scope)."""
        if not self.principals:
            raise ValueError("no principals: a scope needs at least user:<name>")
        joined = ",".join(sorted(self.principals))
        return hashlib.sha256(joined.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class UserAccess:
    """A test or realm user as principals.json describes it. Groups are full principal strings."""

    groups: frozenset[str]
    roles: frozenset[str]


@dataclass(frozen=True)
class Claims:
    """The verified part of an access token that the server uses."""

    username: str
    roles: frozenset[str]


class JwksCache:
    """Public keys of the realm by key id: refreshed after the TTL, or once for an unknown id."""

    def __init__(
        self,
        fetch: Callable[[], Mapping[str, Any]],
        *,
        ttl: float = JWKS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._ttl = ttl
        self._clock = clock
        self._keys: dict[str, Any] = {}
        self._last_refresh: float | None = None

    def key(self, kid: str) -> Any:
        now = self._clock()
        last = self._last_refresh
        expired = last is None or now - last >= self._ttl
        unknown_kid = (
            kid not in self._keys and last is not None and now - last >= UNKNOWN_KID_MIN_INTERVAL
        )
        if expired or unknown_kid:
            self._refresh()
        if kid not in self._keys:
            raise AuthError("unknown signing key")
        return self._keys[kid]

    def _refresh(self) -> None:
        document = self._fetch()
        keys: dict[str, Any] = {}
        for entry in document.get("keys", []):
            if not isinstance(entry, dict) or entry.get("kty") != "RSA":
                continue
            if entry.get("use", "sig") != "sig":
                continue  # the realm also publishes RSA-OAEP encryption keys; they never sign
            kid = entry.get("kid")
            if not isinstance(kid, str):
                continue
            try:
                keys[kid] = jwt.PyJWK(dict(entry)).key
            except jwt.PyJWTError:
                continue
        self._keys = keys
        self._last_refresh = self._clock()


def bearer_token(header: str | None) -> str:
    """The token from `Authorization: Bearer <token>`, or AuthError."""
    if not header:
        raise AuthError("missing Authorization header")
    parts = header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthError("Authorization header is not a bearer token")
    return parts[1].strip()


def verify_token(
    token: str,
    *,
    issuer: str,
    jwks: JwksCache,
    leeway: int = LEEWAY_SECONDS,
) -> Claims:
    """Verify signature, algorithm, issuer, expiry and audience, then return the claims."""
    if not token:
        raise AuthError("missing token")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise AuthError("malformed token") from exc
    if header.get("alg") != ALGORITHM:
        raise AuthError("unsupported signing algorithm")
    kid = header.get("kid")
    if not isinstance(kid, str):
        raise AuthError("token has no key id")
    try:
        key = jwks.key(kid)
    except AuthError:
        raise
    except Exception as exc:  # keys unreachable or unreadable: fail closed, never a 500
        raise AuthError("signing keys unavailable") from exc
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=[ALGORITHM],
            issuer=issuer,
            leeway=leeway,
            options={"require": ["exp", "iss"], "verify_aud": False},
        )
    except jwt.PyJWTError as exc:
        raise AuthError(f"token rejected: {type(exc).__name__}") from exc

    audience = claims.get("aud")
    audiences = {audience} if isinstance(audience, str) else set(audience or [])
    if AUDIENCE not in audiences and claims.get("azp") != AUDIENCE:
        raise AuthError("token is for another client")

    username = claims.get("preferred_username")
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise AuthError("token has no usable username")

    realm = claims.get("realm_access")
    raw_roles = realm.get("roles") if isinstance(realm, dict) else None
    roles = frozenset(
        role
        for role in (raw_roles if isinstance(raw_roles, list) else [])
        if isinstance(role, str)
        and ROLE_RE.match(role)
        and role not in IGNORED_ROLES
        and not role.startswith("default-roles-")
    )
    return Claims(username=username, roles=roles)


def resolve_scope(claims: Claims, group_principals: Iterable[str]) -> Scope:
    """Principals for a verified identity: its user, its roles, and the group rows it holds."""
    groups = {
        principal
        for principal in group_principals
        if principal.startswith("group:") and PRINCIPAL_RE.match(principal)
    }
    principals = {f"user:{claims.username}"}
    principals.update(f"role:{role}" for role in claims.roles)
    principals.update(groups)
    return Scope(username=claims.username, principals=frozenset(principals))


def load_users(path: Path = PRINCIPALS_PATH) -> dict[str, UserAccess]:
    """The users and their group rows from knowledge/config/principals.json."""
    document = json.loads(path.read_text(encoding="utf-8"))
    known = set(document["groups"])
    for group in known:
        if not GROUP_NAME_RE.match(group):
            raise ValueError(f"group name is not usable: {group!r}")
    users: dict[str, UserAccess] = {}
    for username, entry in document["users"].items():
        if not USERNAME_RE.match(username):
            raise ValueError(f"username is not usable: {username!r}")
        groups = set(entry.get("groups", []))
        unknown = groups - known
        if unknown:
            raise ValueError(f"unknown group for {username}: {sorted(unknown)}")
        roles = set(entry.get("roles", []))
        users[username] = UserAccess(
            groups=frozenset(f"group:{group}" for group in groups),
            roles=frozenset(roles),
        )
    return users


def principal_rows(users: Mapping[str, UserAccess]) -> list[tuple[str, str]]:
    """Rows for kl.user_principal: (username, group principal). Roles come from the token."""
    rows: list[tuple[str, str]] = []
    for username in sorted(users):
        for principal in sorted(users[username].groups):
            rows.append((username, principal))
    return rows
