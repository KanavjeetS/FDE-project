"""Helpers for the Gate 5 acceptance suite (Phase 5, task 5.8). Nothing here prints a secret.

ERPNext is reached the way Gate 3 reaches it: the frontend proxy pins every request to the default
site (erp.localhost), so learner1.localhost is served by the backend container on its own port 8000,
with the Host header set to the site. `ExecTransport` runs each request inside that container
(`docker exec`, python3 with urllib, gate3's `_status_in_container` model). The Authorization value
travels as an environment variable of the docker client and the body on stdin, so no key or secret
is ever an argument of a process. The real `ErpClient` takes `ExecTransport` as its httpx transport.

The service connects to the dev database as the application login (`SET ROLE ct_actions`), exactly
as the worker does in production. The owner login is used only to seed the authority table.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote
from uuid import uuid4

import httpx
import psycopg

from ct_actions import service, worker
from ct_actions.catalogue import REGISTRY
from ct_actions.config import Settings
from ct_actions.db import connect_actions
from ct_actions.erp import ErpClient
from ct_actions.ports import ErpTimeout

Connection = psycopg.Connection[tuple[object, ...]]

REPO: Final[Path] = Path(__file__).resolve().parents[2]
AUTHORITY: Final[Path] = REPO / "actions" / "config" / "authority.json"
SITE: Final[str] = "learner1.localhost"
# The base URL the ErpClient is built with. The transport below sends to the backend, not here.
ERP_BASE: Final[str] = f"http://{SITE}:8080"
COMPOSE: Final[tuple[str, ...]] = (
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/docker-compose.yml",
    "--profile",
    "core",
    "--profile",
    "erp",
)
AUTH_ENV: Final[str] = "CT_GATE5_AUTH"
# Headers the transport never forwards: the auth value is passed out of band, the rest is set by
# urllib itself.
_NOT_FORWARDED: Final[frozenset[str]] = frozenset(
    {"authorization", "host", "content-length", "accept-encoding", "connection", "user-agent"}
)
# Runs inside the backend container: one request to 127.0.0.1:8000 with the site as Host.
_PROBE: Final[str] = (
    "import base64, json, os, sys, urllib.error, urllib.request\n"
    "env = json.loads(sys.stdin.read())\n"
    "data = base64.b64decode(env['body']) if env['body'] else None\n"
    "req = urllib.request.Request('http://127.0.0.1:8000' + env['path'], data=data,"
    " method=env['method'])\n"
    "for key, value in env['headers'].items():\n"
    "    req.add_header(key, value)\n"
    "auth = os.environ.get('CT_GATE5_AUTH', '')\n"
    "if auth:\n"
    "    req.add_header('Authorization', auth)\n"
    "req.add_header('Host', env['site'])\n"
    "try:\n"
    "    resp = urllib.request.urlopen(req, timeout=25)\n"
    "    status, body = resp.status, resp.read()\n"
    "except urllib.error.HTTPError as exc:\n"
    "    status, body = exc.code, exc.read()\n"
    "sys.stdout.write(json.dumps({'status': status, 'body': base64.b64encode(body).decode()}))\n"
)

# The two learner1 values in .env are the rotated API key and secret of the service user
# (ERPNEXT_LEARNER1_*, written by reset_learner). The ERPNEXT_SERVICE_* pair is empty.
KEY_NAME: Final[str] = "ERPNEXT_LEARNER1_API_KEY"
SECRET_NAME: Final[str] = "ERPNEXT_LEARNER1_API_SECRET"  # noqa: S105 - an env var name, not a value
RUN: Final[str] = uuid4().hex[:8]  # unique per pytest run: reasons, names and ids carry it
OVER_TEN_K: Final[float] = 10_000.0


class ExecTransport(httpx.BaseTransport):
    """httpx transport that sends each request to ERPNext inside the backend container."""

    def __init__(self, container: str, site: str = SITE, timeout: float = 60.0) -> None:
        self._container = container
        self._site = site
        self._timeout = timeout

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in _NOT_FORWARDED
        }
        envelope = {
            "method": request.method,
            "path": request.url.raw_path.decode("ascii"),
            "headers": headers,
            "site": self._site,
            "body": base64.b64encode(request.content).decode("ascii"),
        }
        env = {**os.environ, AUTH_ENV: request.headers.get("authorization", "")}
        try:
            argv = [
                "docker",
                "exec",
                "-i",
                "-e",
                AUTH_ENV,
                self._container,
                "python3",
                "-c",
                _PROBE,
            ]
            done = subprocess.run(  # noqa: S603 - fixed argv; the value travels in the environment
                argv,
                input=json.dumps(envelope),
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=self._timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            # The outcome is unknown to the caller: the service treats a transport error as a lost
            # response (ErpClient maps it to ErpTimeout). The text names no detail.
            raise httpx.ConnectError("the ERPNext call did not complete") from None
        if done.returncode != 0:
            raise httpx.ConnectError("the ERPNext call did not complete")
        try:
            reply = json.loads(done.stdout.strip().splitlines()[-1])
            body = base64.b64decode(reply["body"])
            status = int(reply["status"])
        except (ValueError, KeyError, IndexError):
            raise httpx.ConnectError("the ERPNext reply was unreadable") from None
        return httpx.Response(
            status, headers={"content-type": "application/json"}, content=body, request=request
        )


@dataclass(frozen=True)
class Credentials:
    key: str
    secret: str

    def __repr__(self) -> str:  # never show the secret, even in a failed assertion
        return "Credentials(<redacted>)"


def credentials_of(settings: Mapping[str, str]) -> Credentials:
    key = settings.get(KEY_NAME, "")
    secret = settings.get(SECRET_NAME, "")
    return Credentials(key, secret)


def settings_for(base: Mapping[str, str]) -> Settings:
    """The application settings with the learner1 service user as the ERPNext identity."""
    creds = credentials_of(base)
    return replace(
        Settings.from_env(base),
        erp_url=ERP_BASE,
        erp_key=creds.key,
        erp_secret=creds.secret,
    )


def org_of(base: Mapping[str, str]) -> str:
    first = base.get("CT_ORG_IDS", "").split(",")[0].strip()
    return first


def container_id() -> str:
    """The backend container of the running stack. Skipped by the caller when it is absent."""
    done = subprocess.run(  # noqa: S603 - fixed argv
        [*COMPOSE, "ps", "-q", "backend"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    ids = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    if done.returncode != 0 or not ids:
        raise RuntimeError("the ERPNext backend container is not running")
    return ids[0]


def erp_http(creds: Credentials, container: str) -> httpx.Client:
    """A plain httpx client on ERPNext as the service user, for reads and for raw requests."""
    return httpx.Client(
        base_url=ERP_BASE,
        headers={
            "Authorization": f"token {creds.key}:{creds.secret}",
            "Accept": "application/json",
        },
        transport=ExecTransport(container),
        timeout=60.0,
    )


def erp_client(settings: Settings, container: str) -> ErpClient:
    """The real ErpClient on learner1, its transport in the backend container."""
    return ErpClient(
        settings.erp_url,
        settings.erp_key,
        settings.erp_secret,
        transport=ExecTransport(container),
        timeout=60.0,
    )


def bench(method: str, kwargs: Mapping[str, object], timeout: int = 900) -> Any:
    """`bench --site learner1.localhost execute METHOD --kwargs ...`; the last stdout line parsed.

    Used only for the two writes the API cannot make (a stale edit and a test-only cleanup), and
    only on learner1. The kwargs hold document names and values, never a credential.
    """
    done = subprocess.run(  # noqa: S603 - fixed argv
        [
            *COMPOSE,
            "exec",
            "-T",
            "backend",
            "bench",
            "--site",
            SITE,
            "execute",
            method,
            "--kwargs",
            repr(dict(kwargs)),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if done.returncode != 0:
        raise RuntimeError(f"bench {method} exited {done.returncode}")
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1]) if lines else None


# --- ERPNext reads (the service key, as the service reads) ---------------------------------------


def rows(http: httpx.Client, doctype: str, filters: Sequence[Any], fields: Sequence[str]) -> list:
    response = http.get(
        f"/api/resource/{quote(doctype, safe='')}",
        params={
            "filters": json.dumps(list(filters)),
            "fields": json.dumps(list(fields)),
            "limit_page_length": "500",
        },
    )
    if response.status_code != 200:
        raise AssertionError(f"ERPNext list of {doctype} answered {response.status_code}")
    data = response.json().get("data")
    if not isinstance(data, list):
        raise AssertionError(f"ERPNext list of {doctype} had no data list")
    return data


def read_doc(http: httpx.Client, doctype: str, name: str) -> dict[str, Any] | None:
    response = http.get(f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}")
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise AssertionError(f"ERPNext read of {doctype} answered {response.status_code}")
    data = response.json().get("data")
    return data if isinstance(data, dict) else None


def invoice_fields(http: httpx.Client, name: str) -> dict[str, Any]:
    doc = read_doc(http, "Purchase Invoice", name)
    if doc is None:
        raise AssertionError("the invoice is not in ERPNext")
    return doc


def comments_of(http: httpx.Client, doctype: str, name: str) -> list[dict[str, Any]]:
    """The comments of a document, as the desk shows them (frappe's getdoc docinfo). A REST list of
    Comment is refused for an API user without doctype access, so the document load is the read."""
    response = http.get(
        "/api/method/frappe.desk.form.load.getdoc", params={"doctype": doctype, "name": name}
    )
    if response.status_code != 200:
        raise AssertionError(f"ERPNext document load answered {response.status_code}")
    docinfo = response.json().get("docinfo")
    comments = docinfo.get("comments") if isinstance(docinfo, dict) else None
    return list(comments) if isinstance(comments, list) else []


def documents_with_action(http: httpx.Client, doctype: str, action_id: str) -> list[dict[str, Any]]:
    """Every document of `doctype` stamped with this ct_action_id (PO and Communication)."""
    return rows(http, doctype, [["ct_action_id", "=", action_id]], ["name", "docstatus"])


# --- the teardown: release every hold through the action path, keep ont.invoice in step ---------


@dataclass(frozen=True)
class Cleanup:
    """The reads and writes the teardown needs, injected so the order can be unit tested."""

    erp_held: Callable[[str], bool]  # ERPNext on_hold of the invoice
    release_action: Callable[[str], bool]  # release_invoice through the action path: EXECUTED?
    unblock: Callable[[str], None]  # ERPNext unblock_invoice, outside the action path
    ont_held: Callable[[str], bool | None]  # ont.invoice.on_hold, None when ont has no row
    clear_ont: Callable[[str], None]  # ont.invoice.on_hold = false (the owner login)


def release_held(names: Sequence[str], cleanup: Cleanup) -> list[str]:
    """Release each invoice a test held, and return the names still out of step afterwards.

    The release goes through the action path, which writes ERPNext and ont.invoice together. Only
    when that does not release the invoice is ERPNext unblocked directly, and then ont.invoice is
    cleared to match, so ont never reports a hold that ERPNext no longer has. An invoice ERPNext
    shows released while ont still shows it held (the drift an older teardown left) is cleared too.
    """
    drift: list[str] = []
    for name in names:
        if cleanup.erp_held(name) and not cleanup.release_action(name):
            cleanup.unblock(name)
        erp_held = cleanup.erp_held(name)
        if not erp_held and cleanup.ont_held(name):
            cleanup.clear_ont(name)
        ont_held = cleanup.ont_held(name)
        if erp_held or (ont_held is not None and ont_held != erp_held):
            drift.append(name)
    return drift


# --- the service in-process -----------------------------------------------------------------------


@dataclass
class Live:
    """Everything one test needs: settings, the real ErpClient, the raw client and the run id."""

    settings: Settings
    base: Mapping[str, str]
    creds: Credentials
    container: str
    erp: ErpClient
    http: httpx.Client
    org_id: str
    registry: Mapping[Any, Any] = field(default_factory=lambda: REGISTRY)

    def conn(self) -> Connection:
        return connect_actions(self.settings)

    def close(self) -> None:
        self.erp.close()
        self.http.close()


def request(
    live: Live,
    conn: Connection,
    action_type: str,
    *,
    requester: str,
    approver: str | None,
    target: str,
    params: Mapping[str, Any] | None = None,
    reason: str | None = None,
    erp: Any = None,
    confirmed: bool = False,
    scenario_ts: str | None = None,
) -> service.Outcome:
    """service.request with the real ErpClient unless a wrapper is given."""
    return service.request(
        conn,
        erp if erp is not None else live.erp,
        live.registry,
        action_type,
        requester,
        approver,
        target,
        dict(params or {}),
        reason,
        None,
        org_id=live.org_id,
        confirmed=confirmed,
        scenario_ts=scenario_ts,
        now=monotonic_now(),
    )


def undo(
    live: Live,
    conn: Connection,
    action_id: str,
    actor: str,
    *,
    erp: Any = None,
) -> service.Outcome:
    return service.undo(
        conn,
        erp if erp is not None else live.erp,
        live.registry,
        action_id,
        actor,
        now=monotonic_now(),
    )


_CLOCK_LOCK: Final = threading.Lock()
_CLOCK_FLOOR: list[datetime] = [datetime.min.replace(tzinfo=UTC)]


def monotonic_now() -> datetime:
    """The wall clock, never earlier than its last reading in this process. WSL2 steps the host
    clock backwards by up to about two seconds (measured), and a row stamped just before such a step
    would look not yet due to a drain that runs right after it. The gate stamps and drains with this
    one clock, so a due row is always due; the production worker keeps the plain clock."""
    with _CLOCK_LOCK:
        _CLOCK_FLOOR[0] = max(_CLOCK_FLOOR[0], datetime.now(UTC))
        return _CLOCK_FLOOR[0]


def drain(live: Live, conn: Connection, action_id: str, erp: Any = None) -> int:
    """Run the worker over this action's outbox rows until none is due (no sleeping)."""
    return worker.run_once(
        conn,
        erp if erp is not None else live.erp,
        live.registry,
        sleep=lambda _seconds: None,
        now=monotonic_now,
        action_id=action_id,
        limit=10,
    )


def state_of(conn: Connection, action_id: str) -> tuple[str, str | None]:
    row = conn.execute(
        "SELECT state, reason FROM ont.action WHERE id = %s", (action_id,)
    ).fetchone()
    conn.commit()
    if row is None:
        raise AssertionError("the action is not in ont.action")
    return str(row[0]), None if row[1] is None else str(row[1])


def outbox_of(conn: Connection, action_id: str) -> list[tuple[str, int, int | None]]:
    """(state, attempts, response_code) of every outbox row of the action, oldest first."""
    found = conn.execute(
        "SELECT state, attempts, response_code FROM ops.outbox WHERE action_id = %s ORDER BY id",
        (action_id,),
    ).fetchall()
    conn.commit()
    return [(str(s), int(a), None if c is None else int(c)) for s, a, c in found]


def audit_rows(conn: Connection, action_id: str) -> list[dict[str, Any]]:
    """The audit records of one action (ont.audit_record.action_key), with their payload."""
    found = conn.execute(
        "SELECT r.id, p.payload FROM ont.audit_record r"
        " LEFT JOIN ops.audit_payload p ON p.audit_id = r.id"
        " WHERE r.action_key = %s ORDER BY r.created_at, r.id",
        (action_id,),
    ).fetchall()
    conn.commit()
    return [{"id": str(i), "payload": dict(pay or {})} for i, pay in found]


def of_action(conn: Connection, action_id: str) -> str | None:
    """The action this one undoes (ont.action.of_action_id), or None."""
    row = conn.execute("SELECT of_action_id FROM ont.action WHERE id = %s", (action_id,)).fetchone()
    conn.commit()
    return None if row is None or row[0] is None else str(row[0])


class TimeoutAfterWrite:
    """The real ErpClient, except that one named write reaches ERPNext and then the answer is lost.

    The wrapped call runs for real (the document or the email is written once), then ErpTimeout is
    raised, which is what a lost response looks like to the worker. Only the first call of the armed
    method is affected; the retry and the lookups go through the real client.
    """

    def __init__(self, erp: ErpClient, method: str) -> None:
        self._erp = erp
        self._method = method
        self.fired = 0
        self.dotted: list[str] = []  # the method name of every call_method call, in order

    def __getattr__(self, name: str) -> Callable[..., Any]:
        real = getattr(self._erp, name)
        if name != self._method:
            return real

        def lost_response(*args: Any, **kwargs: Any) -> Any:
            if name == "call_method" and args:
                self.dotted.append(str(args[0]))
            if self.fired:
                return real(*args, **kwargs)
            self.fired += 1
            real(*args, **kwargs)
            raise ErpTimeout("timeout")

        return lost_response


def run_tag(prefix: str) -> str:
    """A text that is unique per run, for a reason, a comment or a supplier email."""
    return f"{prefix} {RUN}"


# The replay clock of the purchase tests: a date inside the FY 2017-2019 window of the sample.
SCENARIO_TS: Final[str] = "2019-06-03T09:00:00"
DELIVERY: Final[str] = "2019-06-30"
# The approver of the dev authority table with a limit above the purchase orders of these tests.
APPROVER: Final[str] = "alex.approver"


@dataclass(frozen=True)
class PurchaseInputs:
    supplier: str
    item: str
    company: str


def purchase_inputs(http: httpx.Client) -> PurchaseInputs:
    """One enabled supplier, one purchase item and the company of learner1 (read only)."""
    supplier = rows(http, "Supplier", [["on_hold", "=", 0], ["disabled", "=", 0]], ["name"])
    item = rows(http, "Item", [["is_purchase_item", "=", 1], ["disabled", "=", 0]], ["name"])
    company = rows(http, "Company", [], ["name"])
    if not (supplier and item and company):
        raise AssertionError("learner1 holds no supplier, purchase item or company")
    return PurchaseInputs(
        supplier=str(sorted(r["name"] for r in supplier)[0]),
        item=str(sorted(r["name"] for r in item)[0]),
        company=str(company[0]["name"]),
    )


def po_params(inputs: PurchaseInputs, *, qty: int, rate: int) -> dict[str, Any]:
    """The raise_po parameters for one line of `qty` units at `rate` EUR (total qty * rate)."""
    return {
        "company": inputs.company,
        "currency": "EUR",
        "items": [{"item_code": inputs.item, "qty": qty, "rate": rate, "schedule_date": DELIVERY}],
    }


def raised_po(live: Live, conn: Connection, *, rate: int, label: str) -> tuple[str, str]:
    """A draft purchase order raised by the buyer, as a real action. Returns (action id, name)."""
    inputs = purchase_inputs(live.http)
    raised = request(
        live,
        conn,
        "raise_po",
        requester="ben.buyer",
        approver=None,
        target=inputs.supplier,
        params=po_params(inputs, qty=1, rate=rate),
        reason=run_tag(label),
        scenario_ts=SCENARIO_TS,
    )
    if raised.state.value != "ACCEPTED":
        raise AssertionError(f"raise_po was {raised.state.value}: {raised.reason}")
    if drain(live, conn, raised.action_id) < 1 or state_of(conn, raised.action_id)[0] != "EXECUTED":
        raise AssertionError("the purchase order was not written")
    found = documents_with_action(live.http, "Purchase Order", raised.action_id)
    if len(found) != 1:
        raise AssertionError("the purchase order is not in ERPNext exactly once")
    return raised.action_id, str(found[0]["name"])


def approved_po(live: Live, conn: Connection, po_name: str, *, label: str) -> str:
    """Approve a draft purchase order (the buyer requests, the approver approves). Returns the
    action id. The approver is the person the supplier query later names as draft_approved_by."""
    approved = request(
        live,
        conn,
        "approve_po",
        requester="ben.buyer",
        approver=APPROVER,
        target=po_name,
        reason=run_tag(label),
    )
    if approved.state.value != "ACCEPTED":
        raise AssertionError(f"approve_po was {approved.state.value}: {approved.reason}")
    if (
        drain(live, conn, approved.action_id) < 1
        or state_of(conn, approved.action_id)[0] != "EXECUTED"
    ):
        raise AssertionError("the purchase order was not approved")
    return approved.action_id


def query_params(po_name: str, *, subject: str) -> dict[str, Any]:
    """Supplier query parameters for an approved order (send_email=0: recorded, not sent)."""
    return {
        "supplier_email": "gate5.supplier@example.com",
        "subject": subject,
        "body": "Please confirm the delivery date of the order.",
        "reference_doctype": "Purchase Order",
        "reference_name": po_name,
        "draft_approved_by": APPROVER,
        "send_email": 0,
    }
