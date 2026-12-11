#!/usr/bin/env python3
"""Converge the Keycloak test users, the ct-bridge client and the user-to-organisation tuples.

Phase 2, task 2.13 (spec_2_13 section 2.4). Run with `python3 -I infra/scripts/foundry_auth.py`
after api-gateway has pushed the p2p model (the OpenFGA store and its model must exist). Each
step converges to infra/keycloak/ct-test-users.json, so a second run creates nothing.

Secrets come from the environment only. They are never printed, logged or put in a URL. A failed
step raises AuthError with the step name and the HTTP status; response bodies are not shown.
Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
USERS_FILE: Final[Path] = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"
REALM_ROLES: Final[tuple[str, ...]] = (
    "buyer",
    "ap_clerk",
    "ap_manager",
    "approver",
    "analyst",
    "bridge",
)
MANAGED_ROLES: Final[frozenset[str]] = frozenset((*REALM_ROLES, "admin"))
BRIDGE_ROLE: Final[str] = "bridge"
SELF_CHECK_USER: Final[str] = "ct-ap-clerk"
AUDIENCE: Final[str] = "openfoundry"
PUBLIC_CLIENT: Final[str] = "openfoundry"
PENDING_STORE: Final[str] = "pending-foundry-init"
MAX_KEYS_PER_WRITE: Final[int] = 100
TIMEOUT_SECONDS: Final[float] = 30.0
ORG_ID_RE: Final[re.Pattern[str]] = re.compile(r"^org\.[a-z0-9]+\.[A-Za-z0-9._@-]+$")
MODEL_MISSING: Final[str] = "api-gateway has not pushed the p2p model yet"

Transport = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, bytes]]
TupleKey = tuple[str, str, str]


class AuthError(Exception):
    """A failed step. The text names the step and the HTTP status, never a value."""


class ConfigError(AuthError):
    """Missing or invalid configuration. The exit code is 2."""


@dataclass(frozen=True)
class UserSpec:
    username: str
    id: str
    realm_roles: tuple[str, ...]
    fga_roles: tuple[str, ...]
    password_env: str


@dataclass(frozen=True)
class UsersFile:
    realm: str
    tenant: str
    users: tuple[UserSpec, ...]
    disable_upstream: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    realm: str
    tenant: str
    keycloak_url: str
    keycloak_admin: str
    keycloak_admin_password: str = field(repr=False)
    openfga_url: str
    openfga_store_id: str
    org_ids: tuple[str, ...]
    bridge_client_id: str
    bridge_client_secret: str = field(repr=False)
    users: tuple[UserSpec, ...]
    disable_upstream: tuple[str, ...]
    passwords: Mapping[str, str] = field(repr=False)


def urllib_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> tuple[int, bytes]:
    """The real transport: one HTTP request. Error statuses are returned, not raised."""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def load_users_file(path: Path = USERS_FILE) -> UsersFile:
    data = json.loads(path.read_text(encoding="utf-8"))
    users = tuple(
        UserSpec(
            username=str(raw["username"]),
            id=str(raw["id"]),
            realm_roles=tuple(str(r) for r in raw["realmRoles"]),
            fga_roles=tuple(str(r) for r in raw["fgaRoles"]),
            password_env=str(raw["passwordEnv"]),
        )
        for raw in data["users"]
    )
    return UsersFile(
        realm=str(data["realm"]),
        tenant=str(data["tenant"]),
        users=users,
        disable_upstream=tuple(str(u) for u in data["disableUpstreamUsers"]),
    )


def load_config(env: Mapping[str, str], users_path: Path = USERS_FILE) -> Config:
    spec = load_users_file(users_path)
    required = [
        "KEYCLOAK_ADMIN_PASSWORD",
        "CT_BRIDGE_CLIENT_SECRET",
        "OPENFGA_STORE_ID",
        *(user.password_env for user in spec.users),
    ]
    missing = [name for name in required if not env.get(name)]
    if missing:
        raise ConfigError(f"not set: {', '.join(missing)} (run make env)")
    store = env["OPENFGA_STORE_ID"]
    if store == PENDING_STORE:
        raise ConfigError("OPENFGA_STORE_ID is still pending: run make foundry-init first")
    org_ids = tuple(
        part.strip() for part in env.get("CT_ORG_IDS", "org.ct.fixture").split(",") if part.strip()
    )
    for org in org_ids:
        if not ORG_ID_RE.fullmatch(org):
            raise ConfigError("CT_ORG_IDS holds an id that OpenFGA cannot take (dot form only)")
    return Config(
        realm=spec.realm,
        tenant=spec.tenant,
        keycloak_url=env.get("KEYCLOAK_URL", "http://localhost:8180"),
        keycloak_admin=env.get("KEYCLOAK_ADMIN", "admin"),
        keycloak_admin_password=env["KEYCLOAK_ADMIN_PASSWORD"],
        openfga_url=env.get("OPENFGA_URL", "http://localhost:8280"),
        openfga_store_id=store,
        org_ids=org_ids,
        bridge_client_id=env.get("CT_BRIDGE_CLIENT_ID", "ct-bridge"),
        bridge_client_secret=env["CT_BRIDGE_CLIENT_SECRET"],
        users=spec.users,
        disable_upstream=spec.disable_upstream,
        passwords={user.username: env[user.password_env] for user in spec.users},
    )


class Http:
    """JSON and form requests through the transport. A status outside `allowed` is an error."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def send(
        self,
        step: str,
        method: str,
        url: str,
        *,
        body: object = None,
        form: Mapping[str, str] | None = None,
        token: str | None = None,
        allowed: tuple[int, ...] = (200, 201, 204),
    ) -> tuple[int, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        data: bytes | None = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        try:
            status, raw = self._transport(method, url, headers, data)
        except OSError:
            raise AuthError(f"{step}: connection failed") from None
        if status not in allowed:
            raise AuthError(f"{step}: HTTP {status}")
        return status, _decode(raw)


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _dict(value: object, step: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AuthError(f"{step}: unexpected reply")
    return value


def _list(value: object, step: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise AuthError(f"{step}: unexpected reply")
    return value


def _chunks[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _admin_token(http: Http, config: Config) -> str:
    _, body = http.send(
        "admin token",
        "POST",
        f"{config.keycloak_url}/auth/realms/master/protocol/openid-connect/token",
        form={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": config.keycloak_admin,
            "password": config.keycloak_admin_password,
        },
    )
    token = _dict(body, "admin token").get("access_token")
    if not isinstance(token, str):
        raise AuthError("admin token: no access_token in the reply")
    return token


def _user_profile(http: Http, admin: str, token: str) -> int:
    _, body = http.send("user profile", "GET", f"{admin}/users/profile", token=token)
    profile = _dict(body, "user profile")
    if profile.get("unmanagedAttributePolicy") == "ADMIN_EDIT":
        return 0
    profile["unmanagedAttributePolicy"] = "ADMIN_EDIT"
    http.send("user profile", "PUT", f"{admin}/users/profile", body=profile, token=token)
    return 1


def _role_rep(http: Http, admin: str, token: str, name: str) -> dict[str, Any]:
    _, body = http.send(f"realm role {name}", "GET", f"{admin}/roles/{_quote(name)}", token=token)
    return _dict(body, f"realm role {name}")


def _realm_roles(http: Http, admin: str, token: str) -> int:
    created = 0
    for name in REALM_ROLES:
        status, _ = http.send(
            f"realm role {name}",
            "GET",
            f"{admin}/roles/{_quote(name)}",
            token=token,
            allowed=(200, 404),
        )
        if status == 404:
            http.send(
                f"realm role {name}", "POST", f"{admin}/roles", body={"name": name}, token=token
            )
            created += 1
    return created


def _find_user(http: Http, admin: str, token: str, username: str) -> list[dict[str, Any]]:
    _, body = http.send(
        f"user lookup {username}",
        "GET",
        f"{admin}/users?username={_quote(username)}&exact=true",
        token=token,
    )
    return [u for u in _list(body, f"user lookup {username}") if u.get("username") == username]


def _converge_roles(
    http: Http, admin: str, token: str, user_id: str, desired: set[str]
) -> tuple[int, int]:
    """Add the missing realm roles and remove managed ones the user should not hold."""
    path = f"{admin}/users/{user_id}/role-mappings/realm"
    _, body = http.send("role mappings", "GET", path, token=token)
    current = _list(body, "role mappings")
    held = {str(role["name"]) for role in current}
    to_add = sorted(desired - held)
    to_remove = [r for r in current if r["name"] in MANAGED_ROLES and r["name"] not in desired]
    if to_add:
        reps = [_role_rep(http, admin, token, name) for name in to_add]
        http.send("role mapping add", "POST", path, body=reps, token=token)
    if to_remove:
        reps = [{"id": r["id"], "name": r["name"]} for r in to_remove]
        http.send("role mapping remove", "DELETE", path, body=reps, token=token)
    return len(to_add), len(to_remove)


def _users(http: Http, admin: str, token: str, config: Config) -> tuple[int, int, int]:
    """Import the users, check their ids, converge their fields, password and realm roles."""
    reps = [
        {
            "id": user.id,
            "username": user.username,
            "firstName": "CT",
            "lastName": user.username,
            "email": f"{user.username}@ct.test",
            "emailVerified": True,
            "enabled": True,
            "requiredActions": [],
            "attributes": {"tenant_id": [config.tenant]},
        }
        for user in config.users
    ]
    found = {user.username: _find_user(http, admin, token, user.username) for user in config.users}
    fresh = [rep for user, rep in zip(config.users, reps, strict=True) if not found[user.username]]
    if fresh:
        http.send(
            "user import",
            "POST",
            f"{admin}/partialImport",
            body={"ifResourceExists": "SKIP", "users": fresh},
            token=token,
        )
    updated = added = removed = 0
    for user in config.users:
        matches = found[user.username] or _find_user(http, admin, token, user.username)
        if not matches:
            raise AuthError(f"user {user.username}: missing after the import")
        if matches[0].get("id") != user.id:
            raise AuthError(f"user {user.username}: Keycloak ignored fixed ids")
        _, body = http.send("user read", "GET", f"{admin}/users/{user.id}", token=token)
        current = _dict(body, "user read")
        wanted = {
            **current,
            "firstName": "CT",
            "lastName": user.username,
            "email": f"{user.username}@ct.test",
            "emailVerified": True,
            "enabled": True,
            "requiredActions": [],
            "attributes": {**(current.get("attributes") or {}), "tenant_id": [config.tenant]},
        }
        if wanted != current:
            http.send("user update", "PUT", f"{admin}/users/{user.id}", body=wanted, token=token)
            updated += 1
        password = config.passwords[user.username]
        http.send(
            "user password",
            "PUT",
            f"{admin}/users/{user.id}/reset-password",
            body={"type": "password", "value": password, "temporary": False},
            token=token,
        )
        add, remove = _converge_roles(http, admin, token, user.id, set(user.realm_roles))
        added += add
        removed += remove
    return updated, added, removed


def _disable_upstream(http: Http, admin: str, token: str, usernames: Sequence[str]) -> int:
    changed = 0
    for username in usernames:
        matches = _find_user(http, admin, token, username)
        if not matches:
            continue
        user_id = str(matches[0]["id"])
        _, body = http.send("upstream user read", "GET", f"{admin}/users/{user_id}", token=token)
        rep = _dict(body, "upstream user read")
        if rep.get("enabled") is True:
            rep["enabled"] = False
            http.send(
                "upstream user disable", "PUT", f"{admin}/users/{user_id}", body=rep, token=token
            )
            changed += 1
    return changed


def _bridge_client_rep(config: Config) -> dict[str, Any]:
    return {
        "clientId": config.bridge_client_id,
        "protocol": "openid-connect",
        "enabled": True,
        "publicClient": False,
        "serviceAccountsEnabled": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "implicitFlowEnabled": False,
        "secret": config.bridge_client_secret,
        "attributes": {"access.token.lifespan": "300"},
    }


def _bridge_mappers(tenant: str) -> list[dict[str, Any]]:
    oidc = "openid-connect"
    no_id = {"id.token.claim": "false"}
    return [
        {
            "name": "audience",
            "protocol": oidc,
            "protocolMapper": "oidc-audience-mapper",
            "config": {
                "included.client.audience": AUDIENCE,
                "access.token.claim": "true",
                **no_id,
            },
        },
        {
            "name": "tenant_id",
            "protocol": oidc,
            "protocolMapper": "oidc-hardcoded-claim-mapper",
            "config": {
                "claim.name": "tenant_id",
                "claim.value": tenant,
                "jsonType.label": "String",
                "access.token.claim": "true",
                **no_id,
                "userinfo.token.claim": "false",
            },
        },
        {
            "name": "realm-roles",
            "protocol": oidc,
            "protocolMapper": "oidc-usermodel-realm-role-mapper",
            "config": {
                "claim.name": "roles",
                "jsonType.label": "String",
                "multivalued": "true",
                "access.token.claim": "true",
                **no_id,
                "userinfo.token.claim": "false",
            },
        },
    ]


def _converge_mappers(http: Http, admin: str, token: str, client_id: str, tenant: str) -> int:
    path = f"{admin}/clients/{client_id}/protocol-mappers/models"
    _, body = http.send("client mappers", "GET", path, token=token)
    by_name = {str(m["name"]): m for m in _list(body, "client mappers")}
    changed = 0
    for wanted in _bridge_mappers(tenant):
        current = by_name.get(str(wanted["name"]))
        if current is None:
            http.send("client mapper add", "POST", path, body=wanted, token=token)
            changed += 1
        elif not _config_matches(current, wanted):
            rep = {**current, **wanted, "id": current["id"]}
            mapper_path = f"{path}/{current['id']}"
            http.send("client mapper update", "PUT", mapper_path, body=rep, token=token)
            changed += 1
    return changed


def _config_matches(current: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    held = current.get("config") or {}
    return current.get("protocolMapper") == wanted["protocolMapper"] and all(
        held.get(key) == value for key, value in wanted["config"].items()
    )


def _bridge_client(http: Http, admin: str, token: str, config: Config) -> tuple[str, int]:
    """Create or update ct-bridge with its secret, converge its mappers, and grant bridge."""
    lookup = f"{admin}/clients?clientId={_quote(config.bridge_client_id)}"
    _, body = http.send("client lookup", "GET", lookup, token=token)
    found = _list(body, "client lookup")
    rep = _bridge_client_rep(config)
    if not found:
        http.send("client create", "POST", f"{admin}/clients", body=rep, token=token)
        _, body = http.send("client lookup", "GET", lookup, token=token)
        found = _list(body, "client lookup")
        if not found:
            raise AuthError("client ct-bridge: not found after create")
    client_id = str(found[0]["id"])
    http.send(
        "client update",
        "PUT",
        f"{admin}/clients/{client_id}",
        body={**rep, "id": client_id},
        token=token,
    )
    mappers = _converge_mappers(http, admin, token, client_id, config.tenant)
    _, service = http.send(
        "service account", "GET", f"{admin}/clients/{client_id}/service-account-user", token=token
    )
    service_id = str(_dict(service, "service account")["id"])
    _converge_roles(http, admin, token, service_id, {BRIDGE_ROLE})
    return client_id, mappers


def _read_org_tuples(http: Http, store: str, org_object: str) -> set[TupleKey]:
    found: set[TupleKey] = set()
    token = ""
    while True:
        body: dict[str, Any] = {"tuple_key": {"object": org_object}, "page_size": 100}
        if token:
            body["continuation_token"] = token
        _, data = http.send("OpenFGA read", "POST", f"{store}/read", body=body)
        reply = _dict(data, "OpenFGA read")
        for item in _list(reply.get("tuples", []), "OpenFGA read"):
            key = _dict(item["key"], "OpenFGA read")
            found.add((str(key["user"]), str(key["relation"]), str(key["object"])))
        token = str(reply.get("continuation_token") or "")
        if not token:
            return found


def _write_tuples(http: Http, store: str, writes: list[TupleKey], deletes: list[TupleKey]) -> None:
    operations = [("writes", key) for key in writes] + [("deletes", key) for key in deletes]
    for batch in _chunks(operations, MAX_KEYS_PER_WRITE):
        body: dict[str, Any] = {}
        for kind in ("writes", "deletes"):
            keys = [key for name, key in batch if name == kind]
            if keys:
                body[kind] = {
                    "tuple_keys": [{"user": u, "relation": r, "object": o} for u, r, o in keys]
                }
        http.send("OpenFGA write", "POST", f"{store}/write", body=body)


def _openfga(http: Http, config: Config) -> tuple[int, int]:
    """Converge the organisation role tuples to the users file. Needs the p2p model first."""
    store = f"{config.openfga_url}/stores/{_quote(config.openfga_store_id)}"
    status, body = http.send(
        "OpenFGA model",
        "GET",
        f"{store}/authorization-models?page_size=1",
        allowed=(200, 404),
    )
    if status == 404:
        raise AuthError("OpenFGA store: HTTP 404 (OPENFGA_STORE_ID is unknown to OpenFGA)")
    models = _list(_dict(body, "OpenFGA model").get("authorization_models", []), "OpenFGA model")
    if not models:
        raise AuthError(MODEL_MISSING)
    definitions = _list(models[0].get("type_definitions", []), "OpenFGA model")
    org_type = next((t for t in definitions if t.get("type") == "organization"), None)
    if org_type is None or "ap_clerk" not in (org_type.get("relations") or {}):
        raise AuthError(MODEL_MISSING)
    written = deleted = 0
    for org in config.org_ids:
        org_object = f"organization:{org}"
        desired: set[TupleKey] = {
            (f"user:{user.id}", role, org_object)
            for user in config.users
            for role in user.fga_roles
        }
        existing = _read_org_tuples(http, store, org_object)
        writes = sorted(desired - existing)
        deletes = sorted(existing - desired)
        _write_tuples(http, store, writes, deletes)
        written += len(writes)
        deleted += len(deletes)
    return written, deleted


def _claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("self-check: the reply is not a JWT")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        raise AuthError("self-check: the token payload is not JSON") from None
    return _dict(claims, "self-check")


def _check_claims(
    label: str, claims: Mapping[str, Any], config: Config, role: str, azp: str
) -> None:
    if claims.get("tenant_id") != config.tenant:
        raise AuthError(f"self-check {label}: tenant_id is not {config.tenant}")
    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if AUDIENCE not in audiences:
        raise AuthError(f"self-check {label}: audience {AUDIENCE} is missing")
    if role not in (claims.get("roles") or []):
        raise AuthError(f"self-check {label}: role {role} is missing")
    if claims.get("azp") != azp:
        raise AuthError(f"self-check {label}: azp is not {azp}")


def _self_check(http: Http, config: Config) -> list[str]:
    token_url = f"{config.keycloak_url}/auth/realms/{config.realm}/protocol/openid-connect/token"
    _, body = http.send(
        "self-check password grant",
        "POST",
        token_url,
        form={
            "grant_type": "password",
            "client_id": PUBLIC_CLIENT,
            "username": SELF_CHECK_USER,
            "password": config.passwords[SELF_CHECK_USER],
        },
    )
    user_claims = _claims(str(_dict(body, "self-check").get("access_token", "")))
    _check_claims(SELF_CHECK_USER, user_claims, config, "ap_clerk", PUBLIC_CLIENT)
    _, body = http.send(
        "self-check client credentials",
        "POST",
        token_url,
        form={
            "grant_type": "client_credentials",
            "client_id": config.bridge_client_id,
            "client_secret": config.bridge_client_secret,
        },
    )
    bridge_claims = _claims(str(_dict(body, "self-check").get("access_token", "")))
    _check_claims(
        config.bridge_client_id, bridge_claims, config, BRIDGE_ROLE, config.bridge_client_id
    )
    return [
        f"ok: {SELF_CHECK_USER} token: tenant {config.tenant}, audience {AUDIENCE}, role ap_clerk",
        f"ok: {config.bridge_client_id} token: tenant {config.tenant}, role {BRIDGE_ROLE}",
    ]


def run(config: Config, transport: Transport) -> list[str]:
    """Run every step in order and return the ok lines. Raises AuthError at the first failure."""
    http = Http(transport)
    admin = f"{config.keycloak_url}/auth/admin/realms/{config.realm}"
    token = _admin_token(http, config)
    lines = [
        "ok: user profile allows admin-managed attributes "
        f"(changed {_user_profile(http, admin, token)})"
    ]
    created = _realm_roles(http, admin, token)
    lines.append(f"ok: realm roles present (created {created})")
    updated, added, removed = _users(http, admin, token, config)
    lines.append(
        f"ok: {len(config.users)} test users converged (updated {updated}, "
        f"realm roles added {added}, removed {removed})"
    )
    disabled = _disable_upstream(http, admin, token, config.disable_upstream)
    lines.append(f"ok: upstream users disabled (changed {disabled})")
    _, mappers = _bridge_client(http, admin, token, config)
    lines.append(f"ok: client {config.bridge_client_id} converged (mappers changed {mappers})")
    written, deleted = _openfga(http, config)
    lines.append(
        f"ok: OpenFGA organisation tuples converged (written {written}, deleted {deleted})"
    )
    lines.extend(_self_check(http, config))
    upstream_left = [
        name
        for name in config.disable_upstream
        if any(u.get("enabled") is True for u in _find_user(http, admin, token, name))
    ]
    if upstream_left:
        raise AuthError("upstream users still enabled after the disable step")
    return lines


def main(env: Mapping[str, str] | None = None, transport: Transport | None = None) -> int:
    source: Mapping[str, str] = os.environ if env is None else env
    try:
        config = load_config(source)
        lines = run(config, transport or urllib_transport)
    except ConfigError as error:
        sys.stderr.write(f"foundry-auth: {error}\n")
        return 2
    except AuthError as error:
        sys.stderr.write(f"foundry-auth: {error}\n")
        return 1
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
