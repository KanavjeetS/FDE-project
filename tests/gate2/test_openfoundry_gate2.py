"""Gate 2 suite for the open-foundry integration (Phase 2, task 2.18).

Each test is one Gate 2 item from docs/phases/PHASE_2_PLAN.md, run in production mode through
api-gateway on :4000 with real Keycloak tokens. It needs `make up-foundry`, `make foundry-auth`,
the fixture loaded (`ct_dataplane.bridge.fixture load`) and the bridge run at least once. The names
contain `openfoundry`, so CI skips them under ADR-9.

Reads of open-foundry data use the owner login POSTGRES_USER in a read-only session (audit rows are
not granted to the reconcile role). The only write outside the API is the restore that `restored()`
does after a test changes write-back fields (Invoice.onHold, Invoice.holdComment,
PurchaseOrder.status). Phase 2 has no undo route, so the value is put back by SQL.
Ontology values are never written.

Values come from `ct_dataplane.db.settings()`. Nothing prints or asserts a token, a password or a
secret; assertion messages name users, actions, codes and fields only.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from ct_dataplane.db import connect, settings

REPO_ROOT = Path(__file__).resolve().parents[2]
USERS_FILE = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"
REALM = "openfoundry"
TENANT = "ct"
ORG_ID = "org.ct.fixture"
LOAD_ID = "fixture-20261209"
LOADED_AT = datetime.fromisoformat("2026-12-09T00:00:00+00:00")
ERP_NAME = "ACC-PINV-2018-00042"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
HTTP_TIMEOUT = 60
BRIDGE_TIMEOUT = 900
BRIDGE_BUDGET_SECONDS = 60.0
BRIDGE_OBJECTS = 10_301
BRIDGE_LINKS = 17_288
BRIDGE_TUPLES = 10_300
# Bridged tables in open-foundry (ont tables with rows, plus the empty ones that exist).
BRIDGED_TABLES: tuple[str, ...] = (
    "organization",
    "legal_entity",
    "supplier",
    "employee",
    "material",
    "purchase_order",
    "po_item",
    "purchase_requisition",
    "goods_receipt",
    "invoice",
    "payment",
)
# Write-back fields that actions change in open-foundry ahead of ont (ADR-6, Phase 2 only).
WRITE_BACK: dict[str, tuple[str, ...]] = {
    "invoice": ("on_hold", "hold_comment"),
    "purchase_order": ("status",),
}
FGA_TYPES: tuple[str, ...] = (
    "organization",
    "invoice",
    "supplier",
    "purchase_order",
    "legal_entity",
    "purchase_requisition",
    "po_item",
    "goods_receipt",
    "payment",
    "material",
    "employee",
    "email",
    "process_event",
    "exception",
    "action",
    "audit_record",
)

# Fixture keys (dotted, ADR-16). Gate rows are fixed in dataplane fixture.GATE_KEYS.
INV_SUBMITTED = "inv.fixture.000001"  # SUBMITTED, not held, outstanding > 0
INV_PAID = "inv.fixture.000002"
INV_HELD = "inv.fixture.000003"  # held, 980.00, comment "Fixture hold: price check"
INV_HELD_OVER_10K = "inv.fixture.000004"  # held, 12500.00, comment "Fixture hold: over 10k review"
INV_RETURN = "inv.fixture.000006"
INV_DRAFT = "inv.fixture.000007"
SUP_OPEN = "sup.fixture.000001"
SUP_BLOCKED = "sup.fixture.000002"
SUP_NO_EMAIL = "sup.fixture.000003"
PO_DRAFT = "po.fixture.000001"
PO_SEGREGATED = "po.fixture.000002"  # requested by ct-approver
PO_APPROVED = "po.fixture.000003"
MATERIAL = "mat.fixture.000001"
MATERIAL_UNKNOWN = "mat.fixture.999999"
REQUISITION_REJECTED = "pr.fixture.000241"
EMPLOYEE = "emp.fixture.000001"
HELD_COMMENT_INV_HELD = "Fixture hold: price check"
HELD_COMMENT_INV_OVER_10K = "Fixture hold: over 10k review"
GATE_REASON = "Gate 2 hold"
TEMPLATE_REASON = "${ACTIONS_TOKEN}"

# Manifest messages (packs/p2p/actions/*.yaml), exact.
MSG_HOLD_ROLE = "Only an AP clerk or AP manager may hold an invoice"
MSG_HOLD_RETURN = "A return (debit note) cannot be held"
MSG_HOLD_PAID = "A paid invoice cannot be held"
MSG_HOLD_STATUS = "Only a submitted invoice can be held"
MSG_HOLD_ALREADY = "Invoice is already on hold"
MSG_HOLD_REASON = "A reason is required to hold an invoice"
MSG_HOLD_LONG = "The reason must be at most 500 characters"
MSG_RELEASE_NOT_HELD = "Invoice is not on hold"
MSG_RELEASE_SECOND = "Releasing an invoice over EUR 10,000 needs a second approver other than you"
MSG_RELEASE_OVERRIDE = "Give an override reason, or confirm that the linked exceptions are resolved"
MSG_RAISE_BLOCKED = "The supplier is blocked; no new orders can be raised"
MSG_RAISE_MATERIAL = "The material does not exist"
MSG_RAISE_QUANTITY = "Quantity and unit price must be greater than zero"
MSG_RAISE_APPROVER = "Name an approver other than yourself"
MSG_RAISE_REQUISITION = "The linked requisition is not approved"
MSG_APPROVE_STATE = "Only a draft or pending purchase order can be approved"
MSG_APPROVE_SELF = "You cannot approve a purchase order you requested"
MSG_QUERY_NO_EMAIL = "The supplier has no contact email"
MSG_QUERY_SUBJECT = "A subject and a message are required"
MSG_QUERY_DRAFT = "The draft must be approved by a person before it is sent"
MSG_QUERY_CONFIRM = "A sent email cannot be unsent: confirm the send"

REFUSED_BY_MOCK = 409

BRIDGE_OBJECTS_RE = re.compile(r"objects created=(\d+) updated=(\d+) unchanged=(\d+)")
BRIDGE_LINKS_RE = re.compile(r"bridge links: created=(\d+) updated=(\d+) unchanged=(\d+)")
BRIDGE_TUPLES_RE = re.compile(r"bridge tuples: written=(\d+) deleted=(\d+)")


@dataclass(frozen=True)
class GateUser:
    username: str
    user_id: str
    password_env: str


def _load_users() -> dict[str, GateUser]:
    data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    users: dict[str, GateUser] = {}
    for raw in data["users"]:
        username = str(raw["username"])
        users[username] = GateUser(
            username=username, user_id=str(raw["id"]), password_env=str(raw["passwordEnv"])
        )
    return users


USERS = _load_users()
BUYER = "ct-buyer"
CLERK = "ct-ap-clerk"
MANAGER = "ct-ap-manager"
MANAGER_2 = "ct-ap-manager-2"
APPROVER = "ct-approver"
ANALYST = "ct-analyst"
ADMIN = "ct-admin"
NOBODY = "ct-nobody"
FGA_ONLY = "ct-fga-only"


def _parse(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        parsed: Any = json.loads(raw)
    except ValueError:
        return None
    return parsed


def _request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes]:
    """Plain HTTP to a local service. The suite never reaches a non-local host."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
        raise ValueError("the Gate 2 suite calls local http services only")
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=HTTP_TIMEOUT)
    try:
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        conn.request(method, path, body=body, headers=dict(headers or {}))
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@dataclass(frozen=True)
class Outcome:
    """The REST answer to an action: HTTP status plus the `data` envelope (V15)."""

    status: int
    success: bool
    action_id: str
    errors: tuple[dict[str, Any], ...]
    affected: tuple[Any, ...]

    @classmethod
    def of(cls, status: int, body: Any) -> Outcome:
        data: Any = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            data = {}
        raw_errors = data.get("errors") or []
        errors = tuple(item for item in raw_errors if isinstance(item, dict))
        affected = data.get("affectedObjects") or []
        return cls(
            status=status,
            success=data.get("success") is True,
            action_id=str(data.get("actionId") or ""),
            errors=errors,
            affected=tuple(affected) if isinstance(affected, list) else (),
        )

    @property
    def code(self) -> str:
        return str(self.errors[0].get("code")) if self.errors else "<none>"

    @property
    def message(self) -> str:
        return str(self.errors[0].get("message")) if self.errors else "<none>"


@dataclass(frozen=True)
class BridgeRun:
    code: int
    stdout: str
    stderr: str
    seconds: float

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for prefix, pattern, names in (
            ("objects", BRIDGE_OBJECTS_RE, ("created", "updated", "unchanged")),
            ("links", BRIDGE_LINKS_RE, ("created", "updated", "unchanged")),
            ("tuples", BRIDGE_TUPLES_RE, ("written", "deleted")),
        ):
            match = pattern.search(self.stdout)
            if match is not None:
                for name, value in zip(names, match.groups(), strict=True):
                    counts[f"{prefix}.{name}"] = int(value)
        return counts

    @property
    def clean(self) -> bool:
        return "reconcile: clean" in self.stdout

    def tail(self) -> str:
        """Counts only: the bridge prints no values, keys or secrets (bridge README 2.10)."""
        lines = (self.stdout + self.stderr).strip().splitlines()
        return " | ".join(lines[-6:])[-600:]


class Stack:
    """Every call the suite makes to the running stack."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self.values: dict[str, str] = dict(values)
        self.api = self.values.get("OF_API_URL", "http://localhost:4000").rstrip("/")
        keycloak_port = self.values.get("KEYCLOAK_PORT", "8180")
        self.token_url = (
            f"http://localhost:{keycloak_port}/auth/realms/{REALM}/protocol/openid-connect/token"
        )
        openfga = self.values.get("OPENFGA_URL", "http://localhost:8280").rstrip("/")
        self.fga = f"{openfga}/stores/{self.values.get('OPENFGA_STORE_ID', '')}"
        self.mock = f"http://127.0.0.1:{self.values.get('MOCK_ACTIONS_PORT', '8099')}"
        self._tokens: dict[str, str] = {}

    # --- API and tokens -------------------------------------------------------------------

    def token(self, username: str) -> str:
        cached = self._tokens.get(username)
        if cached is not None:
            return cached
        user = USERS[username]
        password = self.values.get(user.password_env, "")
        if not password:
            pytest.fail(f"{user.password_env} is not set: run make env")
        form = urllib.parse.urlencode(
            {
                "grant_type": "password",
                "client_id": "openfoundry",
                "username": username,
                "password": password,
            }
        ).encode("utf-8")
        status, raw = _request(
            "POST",
            self.token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=form,
        )
        if status != 200:
            pytest.fail(f"password grant for {username} returned HTTP {status}")
        access = _parse(raw)
        token = access.get("access_token") if isinstance(access, dict) else None
        if not isinstance(token, str):
            pytest.fail(f"token response for {username} has no access_token")
        self._tokens[username] = token
        return token

    def user_id(self, username: str) -> str:
        return USERS[username].user_id

    def call(
        self,
        method: str,
        path: str,
        username: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if username is not None:
            headers["Authorization"] = f"Bearer {self.token(username)}"
        data = None if payload is None else json.dumps(dict(payload)).encode("utf-8")
        status, raw = _request(method, f"{self.api}{path}", headers=headers, body=data)
        return status, _parse(raw)

    def act(self, username: str, action: str, params: Mapping[str, Any]) -> Outcome:
        status, body = self.call("POST", f"/api/v1/actions/{action}", username, params)
        return Outcome.of(status, body)

    def get_object(self, plural: str, key: str, username: str) -> tuple[int, dict[str, Any]]:
        status, body = self.call("GET", f"/api/v1/{plural}/{key}", username)
        payload: Any = body.get("data", body) if isinstance(body, dict) else None
        return status, payload if isinstance(payload, dict) else {}

    # --- mock-actions (test control, bearer required) -------------------------------------

    def mock_call(self, method: str, path: str, payload: Mapping[str, Any] | None = None) -> Any:
        token = self.values.get("ACTIONS_TOKEN", "")
        if not token:
            pytest.fail("ACTIONS_TOKEN is not set: run make env")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        data = None if payload is None else json.dumps(dict(payload)).encode("utf-8")
        status, raw = _request(method, f"{self.mock}{path}", headers=headers, body=data)
        if status not in (200, 204):
            pytest.fail(f"mock-actions {method} {path} returned HTTP {status}")
        return _parse(raw)

    def mock_clear(self) -> None:
        self.mock_call("DELETE", "/_test/requests")

    def mock_requests(self) -> list[dict[str, Any]]:
        body = self.mock_call("GET", "/_test/requests")
        return [dict(item) for item in body["requests"]]

    def mock_mode(self, mode: str) -> None:
        self.mock_call("PUT", "/_test/mode", {"mode": mode})

    # --- databases ------------------------------------------------------------------------

    def _of_connect(self, *, read_only: bool = True) -> psycopg.Connection[tuple[object, ...]]:
        """The open-foundry Postgres owner. Reads are read-only at session level; only the
        write-back restore opens a writable session."""
        options = "-c default_transaction_read_only=on" if read_only else ""
        return psycopg.connect(
            host=self.values.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(self.values.get("POSTGRES_PORT", "5433")),
            dbname=self.values.get("POSTGRES_DB", "openfoundry"),
            user=self.values.get("POSTGRES_USER", "openfoundry"),
            password=self.values.get("POSTGRES_PASSWORD", ""),
            connect_timeout=10,
            autocommit=True,
            options=options,
        )

    def of_query(
        self, query: sql.Composed | str, params: Sequence[object] = ()
    ) -> list[tuple[Any, ...]]:
        with self._of_connect() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            return list(cur.fetchall()) if cur.description is not None else []

    def of_write(self, table: str, key: str, values: Mapping[str, object]) -> None:
        """Restore write-back columns only (see module docstring). Never a value of ont."""
        if table not in WRITE_BACK or set(values) - set(WRITE_BACK[table]):
            raise AssertionError(f"restore refused for {table}: not a write-back column")
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(column)) for column in values
        )
        query = sql.SQL("UPDATE public.{} SET {} WHERE _id = %s AND _tenant_id = %s").format(
            sql.Identifier(table), assignments
        )
        with self._of_connect(read_only=False) as conn:
            conn.execute(query, [*values.values(), key, TENANT])

    def of_row(self, table: str, key: str) -> dict[str, Any] | None:
        query = sql.SQL(
            "SELECT row_to_json(t) FROM public.{} AS t WHERE t._id = %s AND t._tenant_id = %s"
        ).format(sql.Identifier(table))
        rows = self.of_query(query, (key, TENANT))
        if not rows:
            return None
        row: Any = rows[0][0]
        return dict(row) if isinstance(row, dict) else None

    def denied_audit_count(self, action: str) -> int:
        rows = self.of_query(
            "SELECT count(*) FROM audit.audit_records "
            "WHERE op_action_type = %s AND detail->>'result' = 'denied'",
            (action,),
        )
        return int(rows[0][0])

    def audit_for(self, action_id: str) -> dict[str, Any] | None:
        rows = self.of_query(
            "SELECT actor_id, op_type, op_action_type, op_action_id, detail "
            "FROM audit.audit_records WHERE op_action_id = %s",
            (action_id,),
        )
        if not rows:
            return None
        actor_id, op_type, action_type, op_action_id, detail = rows[0]
        return {
            "actor_id": actor_id,
            "op_type": op_type,
            "op_action_type": action_type,
            "op_action_id": op_action_id,
            "detail": detail if isinstance(detail, dict) else {},
        }

    def version_sums(self) -> dict[str, tuple[int, int]]:
        sums: dict[str, tuple[int, int]] = {}
        for table in BRIDGED_TABLES:
            query = sql.SQL(
                "SELECT coalesce(sum(_version), 0), count(*) FROM public.{} WHERE _tenant_id = %s"
            ).format(sql.Identifier(table))
            total, count = self.of_query(query, (TENANT,))[0]
            sums[table] = (int(total), int(count))
        return sums

    def ont_row(self, table: str, key: str, columns: Sequence[str]) -> dict[str, Any]:
        """Read one ont row as the owner login, read-only (ont is the system of record)."""
        conn = connect(self.values)
        try:
            conn.read_only = True
            with conn.cursor() as cur:
                query = sql.SQL("SELECT {} FROM ont.{} WHERE id = %s").format(
                    sql.SQL(", ").join(sql.Identifier(column) for column in columns),
                    sql.Identifier(table),
                )
                cur.execute(query, (key,))
                row = cur.fetchone()
                names = [column.name for column in cur.description or []]
            conn.rollback()
        finally:
            conn.close()
        return dict(zip(names, row, strict=True)) if row is not None else {}

    # --- bridge and OpenFGA ---------------------------------------------------------------

    def bridge(self, *args: str) -> BridgeRun:
        started = time.monotonic()
        proc = subprocess.run(  # noqa: S603 fixed argv, no shell
            [sys.executable, "-m", "ct_dataplane.bridge.run", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=BRIDGE_TIMEOUT,
            check=False,
        )
        return BridgeRun(
            code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            seconds=time.monotonic() - started,
        )

    def fga_types(self) -> dict[str, dict[str, Any]]:
        status, raw = _request("GET", f"{self.fga}/authorization-models?page_size=1")
        if status != 200:
            pytest.fail(f"OpenFGA model read returned HTTP {status}")
        body = _parse(raw)
        models = body.get("authorization_models", []) if isinstance(body, dict) else []
        if not models:
            pytest.fail("OpenFGA has no authorization model: api-gateway has not pushed it")
        definitions = models[0].get("type_definitions", [])
        return {
            str(item["type"]): dict(item.get("relations", {}))
            for item in definitions
            if isinstance(item, dict)
        }


def find_values(node: Any, key: str) -> list[Any]:
    """Every value stored under `key` anywhere in a nested JSON object."""
    found: list[Any] = []
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                found.append(value)
            found.extend(find_values(value, key))
    elif isinstance(node, list):
        for item in node:
            found.extend(find_values(item, key))
    return found


def assert_accepted(result: Outcome, action: str) -> None:
    assert result.status == 200, f"{action}: HTTP {result.status}"
    assert result.success, f"{action} was refused: {result.code}: {result.message}"


def assert_refused(
    stack: Stack,
    username: str,
    action: str,
    params: Mapping[str, Any],
    code: str,
    *,
    message: str | None = None,
    table: str | None = None,
    key: str | None = None,
    audit: bool = True,
) -> None:
    """A refusal holds when: HTTP 200, success false, the code and message match, the action
    service was never called, the target row is unchanged, and (when audited) one new denied
    audit record exists for the action type."""
    stack.mock_clear()
    before_row = stack.of_row(table, key) if table and key else None
    before_denied = stack.denied_audit_count(action) if audit else 0
    result = stack.act(username, action, params)
    assert result.status == 200, f"{action} as {username}: HTTP {result.status}"
    assert not result.success, f"{action} as {username} was accepted"
    assert result.code == code, f"{action} as {username}: code {result.code}, expected {code}"
    if message is not None:
        assert result.message == message, (
            f"{action} as {username}: message {result.message!r}, expected {message!r}"
        )
    assert not stack.mock_requests(), f"{action} as {username}: the action service was called"
    if table and key:
        assert stack.of_row(table, key) == before_row, f"{table} {key} changed on a refusal"
    if audit:
        after_denied = stack.denied_audit_count(action)
        assert after_denied == before_denied + 1, (
            f"{action} as {username}: denied audit rows {before_denied} -> {after_denied}"
        )


@contextmanager
def restored(stack: Stack, table: str, key: str) -> Iterator[None]:
    """Put back the write-back columns a test changes, whether the test passes or fails."""
    row = stack.of_row(table, key)
    assert row is not None, f"{table} {key} is not in open-foundry: run make bridge"
    saved = {column: row[column] for column in WRITE_BACK[table]}
    try:
        yield
    finally:
        stack.of_write(table, key, saved)


@pytest.fixture(scope="session")
def stack() -> Stack:
    values = settings()
    if not values.get("OPENFGA_STORE_ID"):
        pytest.fail("OPENFGA_STORE_ID is not set: run make up-foundry first")
    if not values.get("ACTIONS_TOKEN"):
        pytest.fail("ACTIONS_TOKEN is not set: run make env")
    live = Stack(values)
    try:
        status, _ = live.call("GET", "/health")
    except OSError as exc:
        pytest.fail(f"api-gateway is not answering on {live.api}: {type(exc).__name__}")
    if status != 200:
        pytest.fail(f"api-gateway /health returned HTTP {status}: run make up-foundry")
    return live


# --- Gate 2 item: the pack loads in production mode -----------------------------------------


# Must stay the first test: it needs the empty tenant that `make foundry-reset` leaves.
def test_openfoundry_bridge_10k_under_60s(stack: Stack) -> None:
    rows = stack.of_query("SELECT count(*) FROM public.invoice WHERE _tenant_id = %s", (TENANT,))[
        0
    ][0]
    assert rows == 0, (
        f"tenant {TENANT} already holds {rows} invoices: run make foundry-reset first "
        "(the 60 s gate runs on a fresh tenant, spec Q5)"
    )
    run = stack.bridge()
    assert run.code == 0, f"bridge exited {run.code}: {run.tail()}"
    counts = run.counts()
    assert counts.get("objects.created") == BRIDGE_OBJECTS, f"objects: {counts}"
    assert counts.get("links.created") == BRIDGE_LINKS, f"links: {counts}"
    assert counts.get("tuples.written") == BRIDGE_TUPLES, f"tuples: {counts}"
    assert run.clean, f"reconciliation is not clean: {run.tail()}"
    assert run.seconds < BRIDGE_BUDGET_SECONDS, f"bridge took {run.seconds:.1f} s"


def test_openfoundry_pack_loads_in_production_mode(stack: Stack) -> None:
    status, _ = stack.call("GET", "/health")
    assert status == 200
    types = stack.fga_types()
    missing = [name for name in FGA_TYPES if name not in types]
    assert not missing, f"OpenFGA model lacks types: {missing}"
    assert "can_hold" in types["invoice"] and "can_release" in types["invoice"]
    assert "can_raise_po" in types["supplier"] and "can_query" in types["supplier"]
    assert "can_approve" in types["purchase_order"]
    # Production mode disables GraphQL introspection; development mode answers it.
    # First a plain query, so a broken /graphql cannot pass as "introspection refused".
    status, body = stack.call("POST", "/graphql", ANALYST, {"query": "{ __typename }"})
    assert status == 200 and body.get("data"), f"/graphql does not answer: HTTP {status}"
    status, body = stack.call(
        "POST", "/graphql", ANALYST, {"query": "{ __schema { queryType { name } } }"}
    )
    schema = body.get("data", {}).get("__schema") if isinstance(body, dict) else None
    assert status != 200 or schema is None, "GraphQL introspection answered: not production mode"


# --- Gate 2 item: HoldInvoice refusals -------------------------------------------------------


@pytest.mark.parametrize(
    "username", [BUYER, ANALYST, ADMIN, NOBODY], ids=["buyer", "analyst", "admin", "nobody"]
)
def test_openfoundry_hold_refused_without_role_fga(stack: Stack, username: str) -> None:
    assert_refused(
        stack,
        username,
        "HoldInvoice",
        {"invoice": INV_SUBMITTED, "reason": "gate 2 refusal"},
        "AUTHORIZATION_DENIED",
        table="invoice",
        key=INV_SUBMITTED,
    )


def test_openfoundry_hold_refused_by_cel_when_fga_allows(stack: Stack) -> None:
    assert_refused(
        stack,
        FGA_ONLY,
        "HoldInvoice",
        {"invoice": INV_SUBMITTED, "reason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_ROLE,
        table="invoice",
        key=INV_SUBMITTED,
    )


def test_openfoundry_hold_return_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_RETURN, "reason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_RETURN,
        table="invoice",
        key=INV_RETURN,
    )


def test_openfoundry_hold_paid_invoice_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_PAID, "reason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_PAID,
        table="invoice",
        key=INV_PAID,
    )


def test_openfoundry_hold_draft_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_DRAFT, "reason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_STATUS,
        table="invoice",
        key=INV_DRAFT,
    )


def test_openfoundry_hold_already_held_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_HELD, "reason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_ALREADY,
        table="invoice",
        key=INV_HELD,
    )


@pytest.mark.parametrize("reason", ["", "   ", 42], ids=["empty", "blank", "number"])
def test_openfoundry_hold_empty_reason_refused(stack: Stack, reason: object) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_SUBMITTED, "reason": reason},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_REASON,
        table="invoice",
        key=INV_SUBMITTED,
    )


def test_openfoundry_hold_reason_too_long_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_SUBMITTED, "reason": "x" * 501},
        "PRECONDITION_FAILED",
        message=MSG_HOLD_LONG,
        table="invoice",
        key=INV_SUBMITTED,
    )


def test_openfoundry_hold_missing_reason_refused(stack: Stack) -> None:
    # Missing required params are refused before FGA and CEL, so no audit row (spec V3).
    assert_refused(
        stack,
        CLERK,
        "HoldInvoice",
        {"invoice": INV_SUBMITTED},
        "MISSING_REQUIRED_PARAM",
        table="invoice",
        key=INV_SUBMITTED,
        audit=False,
    )


def test_openfoundry_hold_creates_version_and_audit(stack: Stack) -> None:
    with restored(stack, "invoice", INV_SUBMITTED):
        before = stack.of_row("invoice", INV_SUBMITTED)
        assert before is not None
        result = stack.act(CLERK, "HoldInvoice", {"invoice": INV_SUBMITTED, "reason": GATE_REASON})
        assert_accepted(result, "HoldInvoice")
        after = stack.of_row("invoice", INV_SUBMITTED)
        assert after is not None
        assert after["_version"] == before["_version"] + 1, "a valid hold did not create a version"
        assert after["on_hold"] is True, "onHold is not the boolean true"
        assert after["hold_comment"] == GATE_REASON, "holdComment is not the reason"

        rest_status, invoice = stack.get_object("invoices", INV_SUBMITTED, ANALYST)
        assert rest_status == 200
        assert invoice.get("onHold") is True, "REST onHold is not the JSON boolean true"

        audit = stack.audit_for(result.action_id)
        assert audit is not None, "the accepted hold wrote no audit record"
        assert audit["actor_id"] == stack.user_id(CLERK), "audit actor is not the clerk"
        assert audit["op_type"] == "action"
        assert audit["op_action_type"] == "HoldInvoice"
        assert audit["op_action_id"] == result.action_id
        detail = audit["detail"]
        assert detail.get("result") == "success", "audit result is not success"
        assert False in find_values(detail.get("before"), "onHold"), "audit has no before onHold"
        assert True in find_values(detail.get("after"), "onHold"), "audit has no after onHold"


def test_openfoundry_hold_webhook_reaches_actions_with_real_name(stack: Stack) -> None:
    with restored(stack, "invoice", INV_SUBMITTED):
        stack.mock_clear()
        result = stack.act(CLERK, "HoldInvoice", {"invoice": INV_SUBMITTED, "reason": GATE_REASON})
        assert_accepted(result, "HoldInvoice")
        requests = stack.mock_requests()
        assert len(requests) == 1, f"expected 1 action-service call, got {len(requests)}"
        request = requests[0]
        assert request["path"] == "/actions/HoldInvoice"
        assert request["status"] == 202
        assert request["auth_ok"] is True, "the bearer token did not reach the action service"
        body = request["body"]
        assert isinstance(body, dict)
        assert body["erp_name"] == ERP_NAME, "webhook did not carry the real ERPNext name"
        assert body["of_action_id"] == result.action_id
        assert request["idempotency_key"] == result.action_id
        assert body["actor_id"] == stack.user_id(CLERK)
        assert body["target_key"] == INV_SUBMITTED
        assert body["params"]["reason"] == GATE_REASON
        raw = str(request["raw_body"])
        assert "invoice.erpName" not in raw, "a template path was sent unresolved"
        assert "${" not in raw, "a template placeholder was sent unresolved"


def test_openfoundry_hold_rolled_back_when_actions_refuses(stack: Stack) -> None:
    with restored(stack, "invoice", INV_SUBMITTED):
        stack.mock_clear()
        stack.mock_mode("refuse")
        try:
            result = stack.act(
                CLERK, "HoldInvoice", {"invoice": INV_SUBMITTED, "reason": GATE_REASON}
            )
            assert result.status == 200
            assert not result.success, "the hold stood although the action service refused it"
            requests = stack.mock_requests()
            assert len(requests) == 1, f"expected 1 call (4xx is not retried), got {len(requests)}"
            assert requests[0]["status"] == REFUSED_BY_MOCK
        finally:
            stack.mock_mode("accept")
        row = stack.of_row("invoice", INV_SUBMITTED)
        assert row is not None
        assert row["on_hold"] is False, "the refused hold was not rolled back"


def test_openfoundry_reason_with_env_template_stays_literal(stack: Stack) -> None:
    with restored(stack, "invoice", INV_SUBMITTED):
        stack.mock_clear()
        result = stack.act(
            CLERK, "HoldInvoice", {"invoice": INV_SUBMITTED, "reason": TEMPLATE_REASON}
        )
        assert_accepted(result, "HoldInvoice")
        requests = stack.mock_requests()
        assert len(requests) == 1, f"expected 1 action-service call, got {len(requests)}"
        body = requests[0]["body"]
        assert isinstance(body, dict)
        assert body["params"]["reason"] == TEMPLATE_REASON, "the template was resolved"
        raw = str(requests[0]["raw_body"])
        assert TEMPLATE_REASON in raw, "the literal template is missing from the body"


# --- Gate 2 item: ReleaseInvoice refusals and accepted paths --------------------------------


@pytest.mark.parametrize("username", [CLERK, ADMIN], ids=["ap_clerk", "admin"])
def test_openfoundry_release_refused_without_role_fga(stack: Stack, username: str) -> None:
    assert_refused(
        stack,
        username,
        "ReleaseInvoice",
        {"invoice": INV_HELD, "overrideReason": "gate 2 refusal"},
        "AUTHORIZATION_DENIED",
        table="invoice",
        key=INV_HELD,
    )


def test_openfoundry_release_not_held_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        MANAGER,
        "ReleaseInvoice",
        {"invoice": INV_SUBMITTED, "overrideReason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_RELEASE_NOT_HELD,
        table="invoice",
        key=INV_SUBMITTED,
    )


def test_openfoundry_release_over_10k_without_second_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        MANAGER,
        "ReleaseInvoice",
        {"invoice": INV_HELD_OVER_10K, "overrideReason": "gate 2 refusal"},
        "PRECONDITION_FAILED",
        message=MSG_RELEASE_SECOND,
        table="invoice",
        key=INV_HELD_OVER_10K,
    )


def test_openfoundry_release_over_10k_self_as_second_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        MANAGER,
        "ReleaseInvoice",
        {
            "invoice": INV_HELD_OVER_10K,
            "overrideReason": "gate 2 refusal",
            "secondApproverId": stack.user_id(MANAGER),
        },
        "PRECONDITION_FAILED",
        message=MSG_RELEASE_SECOND,
        table="invoice",
        key=INV_HELD_OVER_10K,
    )


def test_openfoundry_release_without_override_or_resolved_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        MANAGER,
        "ReleaseInvoice",
        {"invoice": INV_HELD},
        "PRECONDITION_FAILED",
        message=MSG_RELEASE_OVERRIDE,
        table="invoice",
        key=INV_HELD,
    )


def test_openfoundry_release_accepts_with_override_reason(stack: Stack) -> None:
    with restored(stack, "invoice", INV_HELD):
        stack.mock_clear()
        result = stack.act(
            MANAGER, "ReleaseInvoice", {"invoice": INV_HELD, "overrideReason": "Price checked"}
        )
        assert_accepted(result, "ReleaseInvoice")
        row = stack.of_row("invoice", INV_HELD)
        assert row is not None and row["on_hold"] is False
        requests = stack.mock_requests()
        assert len(requests) == 1 and requests[0]["path"] == "/actions/ReleaseInvoice"
        assert requests[0]["body"]["target_key"] == INV_HELD


def test_openfoundry_release_over_10k_accepts_second_approver(stack: Stack) -> None:
    with restored(stack, "invoice", INV_HELD_OVER_10K):
        stack.mock_clear()
        result = stack.act(
            MANAGER,
            "ReleaseInvoice",
            {
                "invoice": INV_HELD_OVER_10K,
                "overrideReason": "Second approver checked",
                "secondApproverId": stack.user_id(MANAGER_2),
            },
        )
        assert_accepted(result, "ReleaseInvoice")
        row = stack.of_row("invoice", INV_HELD_OVER_10K)
        assert row is not None and row["on_hold"] is False
        requests = stack.mock_requests()
        assert len(requests) == 1
        assert requests[0]["body"]["params"]["second_approver_id"] == stack.user_id(MANAGER_2)


# --- Gate 2 item: RaisePurchaseOrder refusals and the accepted path -------------------------


def _raise_params(**overrides: object) -> dict[str, object]:
    params: dict[str, object] = {
        "supplier": SUP_OPEN,
        "material": MATERIAL,
        "quantity": 5,
        "unitPriceEur": 10.5,
        "approverId": APPROVER_ID,
    }
    params.update(overrides)
    return params


APPROVER_ID = USERS[APPROVER].user_id


@pytest.mark.parametrize(
    "username", [CLERK, APPROVER, ADMIN], ids=["ap_clerk", "approver", "admin"]
)
def test_openfoundry_raise_po_refused_without_role_fga(stack: Stack, username: str) -> None:
    assert_refused(
        stack,
        username,
        "RaisePurchaseOrder",
        _raise_params(),
        "AUTHORIZATION_DENIED",
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_raise_po_blocked_supplier_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "RaisePurchaseOrder",
        _raise_params(supplier=SUP_BLOCKED),
        "PRECONDITION_FAILED",
        message=MSG_RAISE_BLOCKED,
        table="supplier",
        key=SUP_BLOCKED,
    )


def test_openfoundry_raise_po_unknown_material_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "RaisePurchaseOrder",
        _raise_params(material=MATERIAL_UNKNOWN),
        "PRECONDITION_FAILED",
        message=MSG_RAISE_MATERIAL,
        table="supplier",
        key=SUP_OPEN,
    )


@pytest.mark.parametrize(
    ("quantity", "price"),
    [(0, 10.5), (5, 0), ("5", 10.5)],
    ids=["zero-quantity", "zero-price", "text-quantity"],
)
def test_openfoundry_raise_po_zero_quantity_refused(
    stack: Stack, quantity: object, price: object
) -> None:
    assert_refused(
        stack,
        BUYER,
        "RaisePurchaseOrder",
        _raise_params(quantity=quantity, unitPriceEur=price),
        "PRECONDITION_FAILED",
        message=MSG_RAISE_QUANTITY,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_raise_po_self_approver_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "RaisePurchaseOrder",
        _raise_params(approverId=stack.user_id(BUYER)),
        "PRECONDITION_FAILED",
        message=MSG_RAISE_APPROVER,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_raise_po_unapproved_requisition_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "RaisePurchaseOrder",
        _raise_params(requisition=REQUISITION_REJECTED),
        "PRECONDITION_FAILED",
        message=MSG_RAISE_REQUISITION,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_raise_po_accepts_with_no_ontology_effect(stack: Stack) -> None:
    supplier_before = stack.of_row("supplier", SUP_OPEN)
    stack.mock_clear()
    result = stack.act(BUYER, "RaisePurchaseOrder", _raise_params())
    assert_accepted(result, "RaisePurchaseOrder")
    assert result.affected == (), "RaisePurchaseOrder must not create objects in Phase 2 (O2)"
    assert stack.of_row("supplier", SUP_OPEN) == supplier_before
    requests = stack.mock_requests()
    assert len(requests) == 1, f"expected 1 action-service call, got {len(requests)}"
    body = requests[0]["body"]
    assert body["target_type"] == "Supplier"
    assert body["target_key"] == SUP_OPEN
    assert body["erp_name"] is None
    assert body["params"]["material_key"] == MATERIAL


# --- Gate 2 item: ApprovePurchaseOrder refusals and the accepted path -----------------------


@pytest.mark.parametrize("username", [BUYER, ADMIN], ids=["buyer", "admin"])
def test_openfoundry_approve_po_refused_without_role_fga(stack: Stack, username: str) -> None:
    assert_refused(
        stack,
        username,
        "ApprovePurchaseOrder",
        {"po": PO_DRAFT},
        "AUTHORIZATION_DENIED",
        table="purchase_order",
        key=PO_DRAFT,
    )


def test_openfoundry_approve_po_wrong_state_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        APPROVER,
        "ApprovePurchaseOrder",
        {"po": PO_APPROVED},
        "PRECONDITION_FAILED",
        message=MSG_APPROVE_STATE,
        table="purchase_order",
        key=PO_APPROVED,
    )


def test_openfoundry_approve_po_self_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        APPROVER,
        "ApprovePurchaseOrder",
        {"po": PO_SEGREGATED},
        "PRECONDITION_FAILED",
        message=MSG_APPROVE_SELF,
        table="purchase_order",
        key=PO_SEGREGATED,
    )


def test_openfoundry_approve_po_accepts_and_sets_approved(stack: Stack) -> None:
    with restored(stack, "purchase_order", PO_DRAFT):
        stack.mock_clear()
        result = stack.act(APPROVER, "ApprovePurchaseOrder", {"po": PO_DRAFT, "comment": "gate 2"})
        assert_accepted(result, "ApprovePurchaseOrder")
        row = stack.of_row("purchase_order", PO_DRAFT)
        assert row is not None and row["status"] == "APPROVED"
        requests = stack.mock_requests()
        assert len(requests) == 1
        assert requests[0]["body"]["erp_name"] == "PUR-ORD-2018-10001"


# --- Gate 2 item: OpenSupplierQuery refusals and the accepted path --------------------------


def _query_params(**overrides: object) -> dict[str, object]:
    params: dict[str, object] = {
        "supplier": SUP_OPEN,
        "subject": "Invoice query",
        "body": "Please confirm the invoice amount.",
        "draftApprovedBy": "ct-buyer-approval",
        "confirmSend": True,
    }
    params.update(overrides)
    return params


@pytest.mark.parametrize(
    "username", [MANAGER, APPROVER, ADMIN], ids=["ap_manager", "approver", "admin"]
)
def test_openfoundry_supplier_query_refused_without_role_fga(stack: Stack, username: str) -> None:
    assert_refused(
        stack,
        username,
        "OpenSupplierQuery",
        _query_params(),
        "AUTHORIZATION_DENIED",
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_supplier_query_no_contact_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "OpenSupplierQuery",
        _query_params(supplier=SUP_NO_EMAIL),
        "PRECONDITION_FAILED",
        message=MSG_QUERY_NO_EMAIL,
        table="supplier",
        key=SUP_NO_EMAIL,
    )


def test_openfoundry_supplier_query_empty_subject_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "OpenSupplierQuery",
        _query_params(subject=""),
        "PRECONDITION_FAILED",
        message=MSG_QUERY_SUBJECT,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_supplier_query_no_draft_approval_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        CLERK,
        "OpenSupplierQuery",
        _query_params(draftApprovedBy=" "),
        "PRECONDITION_FAILED",
        message=MSG_QUERY_DRAFT,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_supplier_query_not_confirmed_refused(stack: Stack) -> None:
    assert_refused(
        stack,
        BUYER,
        "OpenSupplierQuery",
        _query_params(confirmSend=False),
        "PRECONDITION_FAILED",
        message=MSG_QUERY_CONFIRM,
        table="supplier",
        key=SUP_OPEN,
    )


def test_openfoundry_supplier_query_accepts_with_no_ontology_effect(stack: Stack) -> None:
    supplier_before = stack.of_row("supplier", SUP_OPEN)
    stack.mock_clear()
    result = stack.act(BUYER, "OpenSupplierQuery", _query_params())
    assert_accepted(result, "OpenSupplierQuery")
    assert stack.of_row("supplier", SUP_OPEN) == supplier_before
    requests = stack.mock_requests()
    assert len(requests) == 1
    assert requests[0]["body"]["target_key"] == SUP_OPEN
    assert requests[0]["body"]["erp_name"] is None


# --- Gate 2 item: consent, provenance, bridge ------------------------------------------------


def test_openfoundry_invoice_readable_without_consent_employee_gated(stack: Stack) -> None:
    invoice = stack.ont_row("invoice", INV_SUBMITTED, ["supplier_invoice_no"])
    status, payload = stack.get_object("invoices", INV_SUBMITTED, ANALYST)
    assert status == 200, f"invoice read as analyst: HTTP {status}"
    assert payload.get("erpName") == ERP_NAME, "invoice is redacted without consent"
    assert payload.get("supplierInvoiceNo") == invoice["supplier_invoice_no"]

    employee = stack.ont_row("employee", EMPLOYEE, ["user_code"])
    user_code = employee["user_code"]
    assert user_code, "the fixture employee has no userCode to test the redaction with"
    status, body = stack.call("GET", f"/api/v1/employees/{EMPLOYEE}", ANALYST)
    text = json.dumps(body, default=str) if body is not None else ""
    # The read must succeed and come back redacted: a 404 or 500 would prove nothing.
    assert status == 200, f"employee read as analyst: HTTP {status}"
    assert body["data"]["_consentRestricted"] is True, "Employee is not consent restricted"
    assert str(user_code) not in text, "Employee userCode is readable without consent (D7 gate)"


def test_openfoundry_provenance_preserved(stack: Stack) -> None:
    ont = stack.ont_row(
        "invoice",
        INV_SUBMITTED,
        ["_src_system", "_src_record_id", "_load_id", "_ont_hash", "org_id"],
    )
    status, payload = stack.get_object("invoices", INV_SUBMITTED, ANALYST)
    assert status == 200, f"invoice read as analyst: HTTP {status}"
    assert payload.get("srcSystem") == ont["_src_system"] == "fixture"
    assert payload.get("srcRecordId") == ont["_src_record_id"]
    assert payload.get("loadId") == LOAD_ID
    assert payload.get("ontHash") == ont["_ont_hash"]
    assert payload.get("orgId") == ont["org_id"] == ORG_ID
    loaded = str(payload.get("loadedAt", ""))
    assert loaded, "loadedAt is missing"
    assert datetime.fromisoformat(loaded.replace("Z", "+00:00")) == LOADED_AT, "loadedAt changed"


def test_openfoundry_bridge_second_run_changes_nothing(stack: Stack) -> None:
    first = stack.bridge()
    assert first.code == 0, f"first bridge run exited {first.code}: {first.tail()}"
    sums_before = stack.version_sums()
    second = stack.bridge()
    assert second.code == 0, f"second bridge run exited {second.code}: {second.tail()}"
    counts = second.counts()
    assert counts.get("objects.created") == 0 and counts.get("objects.updated") == 0
    assert counts.get("objects.unchanged") == BRIDGE_OBJECTS, f"objects: {counts}"
    assert counts.get("links.created") == 0 and counts.get("links.updated") == 0
    assert counts.get("links.unchanged") == BRIDGE_LINKS, f"links: {counts}"
    assert counts.get("tuples.written") == 0, f"tuples: {counts}"
    assert stack.version_sums() == sums_before, "a second run changed a row version or count"


def test_openfoundry_bridge_check_is_clean_at_the_end(stack: Stack) -> None:
    run = stack.bridge("--check")
    assert run.code == 0, f"bridge --check exited {run.code}: {run.tail()}"
    assert run.clean, f"reconciliation is not clean: {run.tail()}"
