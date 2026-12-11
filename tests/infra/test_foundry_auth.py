"""Offline tests of infra/scripts/foundry_auth.py (Phase 2, task 2.13; spec_2_13 section 2.4).

No Docker and no network. The script talks HTTP through an injected transport, and FakeWorld
below is an in-memory Keycloak 25 admin API, token endpoints and OpenFGA tuple API. The fake
checks what the real servers check: bearer tokens, the fixed user ids, "already exists" on a
duplicate tuple, the 100-key write limit, and the account-setup rules that the self-check relies
on. Passwords and secrets in the fixtures are sentinels, so a leak is easy to find.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

import pytest

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SCRIPT: Final[Path] = REPO_ROOT / "infra" / "scripts" / "foundry_auth.py"
USERS_FILE: Final[Path] = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"
ORG: Final[str] = "organization:org.ct.fixture"
ADMIN_PASSWORD: Final[str] = "SENTINEL-keycloak-admin-7f3a"
BRIDGE_SECRET: Final[str] = "SENTINEL-bridge-secret-91c2"
UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
ID_IN_PATH_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}")
UPSTREAM: Final[dict[str, str]] = {
    "dr-test": "d0000000-0000-4000-8000-000000000001",
    "admin-test": "d0000000-0000-4000-8000-000000000002",
}


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("foundry_auth", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["foundry_auth"] = module
    spec.loader.exec_module(module)
    return module


foundry_auth = _load_script()


def _users() -> list[dict[str, Any]]:
    data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    users: list[dict[str, Any]] = data["users"]
    return users


def _jwt(claims: Mapping[str, Any]) -> str:
    def encode(part: Mapping[str, Any]) -> str:
        raw = json.dumps(part, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return f"{encode({'alg': 'none'})}.{encode(claims)}.sig"


class FakeWorld:
    """Keycloak and OpenFGA in memory. Callable as the script's transport."""

    def __init__(self) -> None:
        self.realm_roles: dict[str, str] = {"admin": "r-admin"}
        self.profile: dict[str, Any] = {"attributes": [], "unmanagedAttributePolicy": None}
        self.users: dict[str, dict[str, Any]] = {}
        self.user_roles: dict[str, set[str]] = {}
        self.passwords: dict[str, str] = {}
        self.clients: dict[str, dict[str, Any]] = {}
        self.mappers: dict[str, dict[str, dict[str, Any]]] = {}
        self.service_users: dict[str, str] = {}
        self.fga: set[tuple[str, str, str]] = set()
        self.store_exists = True
        self.model_present = True
        self.ignore_fixed_ids = False
        self.tenant_claim = "ct"
        self.fail_on: tuple[str, str, int] | None = None
        self.calls: list[tuple[str, str]] = []
        self.mutations: list[str] = []
        self.fga_call_sizes: list[int] = []
        self.counter = 0
        for name, user_id in UPSTREAM.items():
            self.users[user_id] = _user_rep(user_id, name, enabled=True, tenant="default")
            self.user_roles[user_id] = {"admin"} if name == "admin-test" else set()

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        parts = urlsplit(url)
        path = parts.path
        self.calls.append((method, url))
        if self.fail_on is not None and self.fail_on[0] == method and self.fail_on[1] in path:
            return self.fail_on[2], f"upstream said {ADMIN_PASSWORD}".encode()
        if method == "POST" and path == "/auth/realms/master/protocol/openid-connect/token":
            return self._admin_token(body or b"")
        if method == "POST" and path == "/auth/realms/openfoundry/protocol/openid-connect/token":
            return self._user_token(body or b"")
        if path.startswith("/stores/"):
            return self._fga(method, path, body)
        prefix = "/auth/admin/realms/openfoundry"
        if not path.startswith(prefix):
            return 404, b""
        if headers.get("Authorization") != "Bearer admin-token":
            return 401, b""
        if method != "GET":
            self.mutations.append(f"{method} {ID_IN_PATH_RE.sub('{id}', path[len(prefix) :])}")
        return self._admin(method, path[len(prefix) :], parts.query, body)

    # --- token endpoints -------------------------------------------------------------------

    def _admin_token(self, body: bytes) -> tuple[int, bytes]:
        form = _form(body)
        ok = (
            form.get("grant_type") == "password"
            and form.get("client_id") == "admin-cli"
            and form.get("username") == "admin"
            and form.get("password") == ADMIN_PASSWORD
        )
        return (200, _json({"access_token": "admin-token"})) if ok else (401, _json({}))

    def _user_token(self, body: bytes) -> tuple[int, bytes]:
        form = _form(body)
        if form.get("grant_type") == "password":
            username = form.get("username", "")
            user = self._user_by_name(username)
            if user is None or self.passwords.get(username) != form.get("password"):
                return 401, _json({"error": "invalid_grant"})
            if form.get("client_id") != "openfoundry" or not user["enabled"]:
                return 400, _json({"error": "invalid_grant"})
            if user["requiredActions"] or not (user["firstName"] and user["lastName"]):
                return 400, _json({"error": "Account is not fully set up"})
            claims = self._claims(user["id"], "openfoundry", "openfoundry")
            return 200, _json({"access_token": _jwt(claims)})
        if form.get("grant_type") == "client_credentials":
            client = next(
                (c for c in self.clients.values() if c["clientId"] == form.get("client_id")),
                None,
            )
            if client is None or client.get("secret") != form.get("client_secret"):
                return 401, _json({"error": "unauthorized_client"})
            service = self.service_users[client["id"]]
            claims = self._claims(service, "openfoundry", client["clientId"])
            return 200, _json({"access_token": _jwt(claims)})
        return 400, _json({"error": "unsupported_grant_type"})

    def _claims(self, user_id: str, audience: str, azp: str) -> dict[str, Any]:
        return {
            "sub": user_id,
            "aud": audience,
            "azp": azp,
            "tenant_id": self.tenant_claim,
            "roles": sorted(self.user_roles.get(user_id, set())),
        }

    # --- Keycloak admin API ----------------------------------------------------------------

    def _admin(self, method: str, sub: str, query: str, body: bytes | None) -> tuple[int, bytes]:
        q = parse_qs(query)
        if sub == "/users/profile":
            if method == "GET":
                return 200, _json(self.profile)
            self.profile = _parse(body)
            return 204, b""
        if sub == "/roles" and method == "POST":
            name = _parse(body)["name"]
            if name in self.realm_roles:
                return 409, b""
            self.realm_roles[name] = self._new_id()
            return 201, b""
        match = re.fullmatch(r"/roles/([a-z_]+)", sub)
        if match and method == "GET":
            name = match.group(1)
            if name not in self.realm_roles:
                return 404, b""
            return 200, _json({"id": self.realm_roles[name], "name": name})
        if sub == "/partialImport" and method == "POST":
            return self._partial_import(_parse(body))
        if sub == "/users" and method == "GET":
            names = q.get("username", [])
            found = [u for u in self.users.values() if u["username"] in names]
            return 200, _json(found)
        match = re.fullmatch(r"/users/([0-9a-z-]+)(/.*)?", sub)
        if match:
            return self._user_route(method, match.group(1), match.group(2) or "", body)
        if sub == "/clients" and method == "GET":
            found = [c for c in self.clients.values() if c["clientId"] in q.get("clientId", [])]
            return 200, _json(found)
        if sub == "/clients" and method == "POST":
            return self._create_client(_parse(body))
        match = re.fullmatch(r"/clients/([0-9a-z-]+)(/.*)?", sub)
        if match:
            return self._client_route(method, match.group(1), match.group(2) or "", body)
        return 404, b""

    def _partial_import(self, data: Mapping[str, Any]) -> tuple[int, bytes]:
        for raw in data["users"]:
            if any(u["username"] == raw["username"] for u in self.users.values()):
                continue  # ifResourceExists SKIP
            user_id = self._new_id() if self.ignore_fixed_ids else str(raw["id"])
            rep = dict(raw)
            rep["id"] = user_id
            rep.setdefault("requiredActions", [])
            self.users[user_id] = rep
            self.user_roles.setdefault(user_id, set())
        return 200, _json({})

    def _user_route(
        self, method: str, user_id: str, rest: str, body: bytes | None
    ) -> tuple[int, bytes]:
        if user_id not in self.users:
            return 404, b""
        user = self.users[user_id]
        if rest == "" and method == "GET":
            return 200, _json(user)
        if rest == "" and method == "PUT":
            rep = _parse(body)
            rep["id"] = user_id
            self.users[user_id] = rep
            return 204, b""
        if rest == "/reset-password" and method == "PUT":
            cred = _parse(body)
            if cred.get("temporary") is not False or cred.get("type") != "password":
                return 400, b""
            self.passwords[user["username"]] = str(cred["value"])
            return 204, b""
        if rest == "/role-mappings/realm":
            if method == "GET":
                roles = [
                    {"id": self.realm_roles[name], "name": name}
                    for name in sorted(self.user_roles[user_id])
                ]
                return 200, _json(roles)
            names = {str(role["name"]) for role in _parse(body)}
            if not names <= set(self.realm_roles):
                return 404, b""
            if method == "POST":
                self.user_roles[user_id] |= names
            elif method == "DELETE":
                self.user_roles[user_id] -= names
            return 204, b""
        return 404, b""

    def _create_client(self, rep: Mapping[str, Any]) -> tuple[int, bytes]:
        if any(c["clientId"] == rep["clientId"] for c in self.clients.values()):
            return 409, b""
        client_id = self._new_id()
        stored = dict(rep)
        stored["id"] = client_id
        self.clients[client_id] = stored
        self.mappers[client_id] = {}
        if rep.get("serviceAccountsEnabled"):
            service = self._new_id()
            self.users[service] = _user_rep(service, f"service-account-{rep['clientId']}")
            self.user_roles[service] = set()
            self.service_users[client_id] = service
        return 201, b""

    def _client_route(
        self, method: str, client_id: str, rest: str, body: bytes | None
    ) -> tuple[int, bytes]:
        if client_id not in self.clients:
            return 404, b""
        if rest == "" and method == "PUT":
            rep = _parse(body)
            rep["id"] = client_id
            self.clients[client_id] = rep
            return 204, b""
        if rest == "/service-account-user" and method == "GET":
            return 200, _json(self.users[self.service_users[client_id]])
        if rest == "/protocol-mappers/models":
            if method == "GET":
                return 200, _json(list(self.mappers[client_id].values()))
            rep = _parse(body)
            mapper_id = self._new_id()
            self.mappers[client_id][mapper_id] = {**rep, "id": mapper_id}
            return 201, b""
        match = re.fullmatch(r"/protocol-mappers/models/([0-9a-z-]+)", rest)
        if match and method == "PUT":
            mapper_id = match.group(1)
            self.mappers[client_id][mapper_id] = {**_parse(body), "id": mapper_id}
            return 204, b""
        return 404, b""

    # --- OpenFGA ---------------------------------------------------------------------------

    def _fga(self, method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
        store = path.split("/")[2]
        if not self.store_exists or store != "store-1":
            return 404, b""
        rest = path.split("/", 3)[3]
        if rest.startswith("authorization-models") and method == "GET":
            models = [_model()] if self.model_present else []
            return 200, _json({"authorization_models": models})
        data = _parse(body)
        if rest == "read" and method == "POST":
            key = data.get("tuple_key", {})
            tuples = [
                {"key": {"user": u, "relation": r, "object": o}}
                for (u, r, o) in sorted(self.fga)
                if u == key.get("user", u) and o == key.get("object", o)
            ]
            return 200, _json({"tuples": tuples, "continuation_token": ""})
        if rest == "write" and method == "POST":
            return self._fga_write(data)
        return 404, b""

    def _fga_write(self, data: Mapping[str, Any]) -> tuple[int, bytes]:
        writes = [_key_tuple(k) for k in data.get("writes", {}).get("tuple_keys", [])]
        deletes = [_key_tuple(k) for k in data.get("deletes", {}).get("tuple_keys", [])]
        size = len(writes) + len(deletes)
        self.fga_call_sizes.append(size)
        if size > 100 or size == 0:
            return 400, b""
        for key in writes:
            if key in self.fga:
                return 400, b""  # OpenFGA: write_failed_due_to_invalid_input (already exists)
        for key in deletes:
            if key not in self.fga:
                return 400, b""
        self.fga.update(writes)
        self.fga.difference_update(deletes)
        return 200, b"{}"

    # --- helpers ---------------------------------------------------------------------------

    def _user_by_name(self, username: str) -> dict[str, Any] | None:
        return next((u for u in self.users.values() if u["username"] == username), None)

    def _new_id(self) -> str:
        self.counter += 1
        return f"{self.counter:08x}-0000-4000-8000-{self.counter:012x}"


def _user_rep(
    user_id: str, username: str, *, enabled: bool = True, tenant: str = "ct"
) -> dict[str, Any]:
    return {
        "id": user_id,
        "username": username,
        "firstName": "CT",
        "lastName": username,
        "email": f"{username}@ct.test",
        "emailVerified": True,
        "enabled": enabled,
        "requiredActions": [],
        "attributes": {"tenant_id": [tenant]},
    }


def _model() -> dict[str, Any]:
    relations = {
        name: {} for name in ("buyer", "ap_clerk", "ap_manager", "approver", "analyst", "admin")
    }
    return {"id": "model-1", "type_definitions": [{"type": "organization", "relations": relations}]}


def _key_tuple(key: Mapping[str, str]) -> tuple[str, str, str]:
    return (key["user"], key["relation"], key["object"])


def _form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}


def _parse(body: bytes | None) -> Any:
    return json.loads(body) if body else {}


def _json(value: object) -> bytes:
    return json.dumps(value).encode("utf-8")


def _env(users: list[dict[str, Any]]) -> dict[str, str]:
    env = {
        "KEYCLOAK_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "CT_BRIDGE_CLIENT_SECRET": BRIDGE_SECRET,
        "OPENFGA_STORE_ID": "store-1",
    }
    for user in users:
        env[user["passwordEnv"]] = f"SENTINEL-{user['passwordEnv']}-x"
    return env


def _expected_tuples(users: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    return {(f"user:{user['id']}", role, ORG) for user in users for role in user["fgaRoles"]}


@pytest.fixture
def world() -> FakeWorld:
    return FakeWorld()


@pytest.fixture
def env() -> dict[str, str]:
    return _env(_users())


def _run(
    env: Mapping[str, str],
    transport: Callable[..., tuple[int, bytes]],
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str, str]:
    code = foundry_auth.main(env, transport=transport)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_first_run_converges_roles_users_client_and_tuples(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(env, world, capsys)
    assert code == 0, err
    assert out.splitlines() and all(line.startswith("ok") for line in out.splitlines())
    assert set(foundry_auth.REALM_ROLES) <= set(world.realm_roles)
    assert world.profile["unmanagedAttributePolicy"] == "ADMIN_EDIT"
    for user in _users():
        rep = world.users[user["id"]]
        assert rep["username"] == user["username"]
        assert rep["enabled"] is True and rep["requiredActions"] == []
        assert rep["attributes"] == {"tenant_id": ["ct"]}
        assert world.user_roles[user["id"]] == set(user["realmRoles"])
        assert world.passwords[user["username"]] == env[user["passwordEnv"]]
    for name, user_id in UPSTREAM.items():
        assert world.users[user_id]["enabled"] is False, name
    client = next(c for c in world.clients.values() if c["clientId"] == "ct-bridge")
    assert client["secret"] == BRIDGE_SECRET
    assert client["publicClient"] is False and client["serviceAccountsEnabled"] is True
    assert world.user_roles[world.service_users[client["id"]]] == {"bridge"}
    assert {(s, r, o) for (s, r, o) in world.fga} == _expected_tuples(_users())
    assert BRIDGE_SECRET not in out and ADMIN_PASSWORD not in out


def test_second_run_creates_nothing_and_writes_no_tuples(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(env, world, capsys)[0] == 0
    world.mutations.clear()
    world.fga_call_sizes.clear()
    code, _out, err = _run(env, world, capsys)
    assert code == 0, err
    created = [m for m in world.mutations if m.startswith("POST")]
    assert created == [], created
    assert not [m for m in world.mutations if m.startswith("DELETE")]
    assert world.fga_call_sizes == []
    assert not [m for m in world.mutations if m.startswith("PUT /users/{id}") and "reset" not in m]


def test_a_removed_role_is_deleted_from_keycloak_and_openfga(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(env, world, capsys)[0] == 0
    nobody = next(u["id"] for u in _users() if u["username"] == "ct-nobody")
    world.user_roles[nobody].add("analyst")
    world.fga.add((f"user:{nobody}", "ap_clerk", ORG))
    assert _run(env, world, capsys)[0] == 0
    assert world.user_roles[nobody] == set()
    assert (f"user:{nobody}", "ap_clerk", ORG) not in world.fga


def test_tuple_writes_go_in_batches_of_at_most_one_hundred_keys(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(env, world, capsys)[0] == 0
    stale = [(f"user:stale-{n:03d}", "ap_clerk", ORG) for n in range(150)]
    world.fga.update(stale)
    world.fga_call_sizes.clear()
    assert _run(env, world, capsys)[0] == 0
    assert sum(world.fga_call_sizes) == 150
    assert max(world.fga_call_sizes) <= 100
    assert not any(t[0].startswith("user:stale-") for t in world.fga)


def test_secrets_never_reach_stdout_stderr_or_the_error_text(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    world.fail_on = ("GET", "/roles/ap_clerk", 500)
    code, out, err = _run(env, world, capsys)
    assert code == 1
    assert "HTTP 500" in err
    for text in (out, err):
        assert "SENTINEL" not in text
        assert BRIDGE_SECRET not in text and ADMIN_PASSWORD not in text


def test_no_secret_appears_in_any_request_url(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(env, world, capsys)[0] == 0
    for _method, url in world.calls:
        assert "SENTINEL" not in url and BRIDGE_SECRET not in url and ADMIN_PASSWORD not in url


def test_a_missing_model_exits_non_zero_with_the_plain_reason(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    world.model_present = False
    code, _out, err = _run(env, world, capsys)
    assert code == 1
    assert "api-gateway has not pushed the p2p model yet" in err
    assert "SENTINEL" not in err


def test_an_unknown_store_exits_non_zero_without_values(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    world.store_exists = False
    code, _out, err = _run(env, world, capsys)
    assert code == 1
    assert "404" in err
    assert "SENTINEL" not in err and "store-1" not in err


def test_keycloak_ignoring_fixed_ids_fails_loudly(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    world.ignore_fixed_ids = True
    code, _out, err = _run(env, world, capsys)
    assert code == 1
    assert "Keycloak ignored fixed ids" in err


def test_a_wrong_tenant_claim_fails_the_self_check(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    world.tenant_claim = "default"
    code, _out, err = _run(env, world, capsys)
    assert code == 1
    assert "tenant_id" in err


def test_a_missing_secret_names_the_variable_and_nothing_else(
    world: FakeWorld, env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    del env["CT_PW_BUYER"]
    code, _out, err = _run(env, world, capsys)
    assert code == 2
    assert "CT_PW_BUYER" in err
    assert "SENTINEL" not in err and world.calls == []


def test_defaults_match_the_compose_ports_and_the_dot_org_key() -> None:
    config = foundry_auth.load_config(_env(_users()))
    assert config.keycloak_url == "http://localhost:8180"
    assert config.keycloak_admin == "admin"
    assert config.openfga_url == "http://localhost:8280"
    assert config.org_ids == ("org.ct.fixture",)
    assert config.bridge_client_id == "ct-bridge"


def test_the_users_file_holds_fixed_ids_and_no_secret_values() -> None:
    data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    assert data["realm"] == "openfoundry"
    assert data["disableUpstreamUsers"] == ["dr-test", "admin-test"]
    ids = [user["id"] for user in data["users"]]
    assert len(set(ids)) == len(ids) == 9
    for user in data["users"]:
        assert UUID_RE.match(user["id"]), user["id"]
        assert set(user) == {"username", "id", "realmRoles", "fgaRoles", "passwordEnv"}
        assert user["passwordEnv"].startswith("CT_PW_")
        assert "password" not in {k.lower() for k in user}


def test_the_script_is_stdlib_only_and_reads_no_dotenv() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    imports = re.findall(r"^(?:from|import) (\w+)", text, re.MULTILINE)
    assert set(imports) <= {
        "__future__",
        "base64",
        "json",
        "os",
        "re",
        "sys",
        "dataclasses",
        "pathlib",
        "typing",
        "urllib",
        "collections",
        "collections.abc",
        "uuid",
    }, imports
    assert re.search(r"\.env\b", text) is None  # os.environ is fine; a dotenv read is not
