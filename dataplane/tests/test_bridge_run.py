"""Unit tests of the bridge sync and CLI (Phase 2, task 2.17; spec 2.7, 2.8, 2.10; U21-U30).

The whole run is offline: FakeBulkApi, FakeOpenFga and FakeKeycloak sit behind one Router, the ont
side is FakeOntReader (the fixture in memory) and the open-foundry side is FakeOfDb (the bulk
fake's state). The live run is in tests/smoke/test_openfoundry_bridge_live.py.
"""

from __future__ import annotations

import hashlib
import io
import json
import random
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from bridge_fakes import (
    FakeBulkApi,
    FakeKeycloak,
    FakeOfDb,
    FakeOntReader,
    FakeOpenFga,
    FakeSleep,
    Router,
    error_response,
)

from ct_dataplane.bridge.client import Response, Transport
from ct_dataplane.bridge.fixture import hashed_props
from ct_dataplane.bridge.ont_hash import ont_hash
from ct_dataplane.bridge.provenance import pascal_case
from ct_dataplane.bridge.run import (
    AUTH,
    INTEGRITY,
    NOT_CLEAN,
    OK,
    REFUSED,
    USAGE,
    BridgeConfig,
    BridgeFailure,
    Deps,
    describe_issue,
    load_config,
    main,
)

SECRET = "not-a-real-secret"  # noqa: S105 - a sentinel value that must never be printed
RECON_PASSWORD = "RECON-sentinel"  # noqa: S105 - sentinel
APP_PASSWORD = "APP-sentinel"  # noqa: S105 - sentinel
ORG = "org.ct.fixture"
ENV: dict[str, str] = {
    "CT_BRIDGE_CLIENT_SECRET": SECRET,
    "CT_RECONCILE_PASSWORD": RECON_PASSWORD,
    "PG_APP_PASSWORD": APP_PASSWORD,
    "OPENFGA_STORE_ID": "store-fixture",
    "OPENFGA_URL": "http://fga.test:8280",
    "KEYCLOAK_URL": "http://kc.test:8180",
    "API_PORT": "4000",
}
BULK = "/api/v1/bulk/upsert"


@dataclass
class Rig:
    api: FakeBulkApi
    keycloak: FakeKeycloak
    openfga: FakeOpenFga
    ont: FakeOntReader
    router: Router
    sleep: FakeSleep = field(default_factory=FakeSleep)

    @property
    def of(self) -> FakeOfDb:
        return FakeOfDb(self.api)


def make_rig(ont: FakeOntReader | None = None) -> Rig:
    api = FakeBulkApi()
    keycloak = FakeKeycloak("ct-bridge", SECRET)
    openfga = FakeOpenFga("store-fixture")
    router = Router({BULK: api, "openid-connect": keycloak, "/stores/store-fixture": openfga})
    return Rig(api, keycloak, openfga, ont or FakeOntReader.from_fixture(), router)


def deps_for(
    rig: Rig, transport: Transport | None = None
) -> Callable[[BridgeConfig], AbstractContextManager[Deps]]:
    @contextmanager
    def _open(cfg: BridgeConfig) -> Iterator[Deps]:
        yield Deps(
            transport=transport or rig.router,
            reader=rig.ont,
            of=rig.of,
            sleep=rig.sleep,
            rng=random.Random(0),
            run_id="br-test-0001",
        )

    return _open


@dataclass(frozen=True)
class Outcome:
    code: int
    out: str
    err: str


SLICE_DIR = Path(tempfile.mkdtemp(prefix="bridge-slice-"))
SLICE_FILE = SLICE_DIR / "sample.jsonl"
SLICE_FILE.write_text('{"po": "po.fixture.000001"}\n', encoding="utf-8")
(SLICE_DIR / "sample.sha256").write_text(
    f"{hashlib.sha256(SLICE_FILE.read_bytes()).hexdigest()}  sample.jsonl\n", encoding="utf-8"
)


def _with_slice(args: tuple[str, ...]) -> tuple[str, ...]:
    """The runs of this file read a valid one-order slice unless the test names its own flag."""
    if "--slice" in args or "--no-slice" in args:
        return args
    return ("--slice", str(SLICE_FILE), *args)


def cli(
    rig: Rig,
    *args: str,
    env: dict[str, str] | None = None,
    transport: Transport | None = None,
) -> Outcome:
    out, err = io.StringIO(), io.StringIO()
    code = main(
        list(_with_slice(args)),
        env=ENV if env is None else env,
        out=out,
        err=err,
        open_deps=deps_for(rig, transport),
    )
    return Outcome(code, out.getvalue(), err.getvalue())


class RefuseNth:
    """A transport that answers the nth bulk POST with `response` and passes everything else on."""

    def __init__(self, inner: Transport, nth: int, response: Response) -> None:
        self._inner = inner
        self._nth = nth
        self._response = response
        self.bodies: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        if url.endswith(BULK):
            self.bodies.append(json.loads(body or b"{}"))
            if len(self.bodies) == self._nth:
                return self._response
        return self._inner.request(method, url, headers, body, timeout)


class AlwaysUnavailable:
    """Every bulk POST answers 503 BATCH_TIMEOUT (retryable), so the retries run out."""

    def __init__(self, inner: Transport) -> None:
        self._inner = inner

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        if url.endswith(BULK):
            return error_response(503, "BATCH_TIMEOUT", retryable=True)
        return self._inner.request(method, url, headers, body, timeout)


def rehash(table: str, row: dict[str, object]) -> None:
    row["_ont_hash"] = ont_hash(pascal_case(table), hashed_props(table, row))


def first_id(rig: Rig, table: str) -> str:
    return str(next(rig.ont.objects(table))["id"])


def bulk_bodies(rig: Rig) -> list[dict[str, Any]]:
    return [json.loads(call.body or b"{}") for call in rig.api.requests]


def tuple_key(object_type: str, object_id: str) -> tuple[str, str, str]:
    return (f"organization:{ORG}", "org", f"{object_type}:{object_id}")


@pytest.fixture
def rig() -> Rig:
    return make_rig()


# --- configuration (spec 2.2) ---------------------------------------------------------------


def test_load_config_reads_the_defaults_and_hides_the_secrets() -> None:
    cfg = load_config(ENV)
    assert cfg.api_base == "http://localhost:4000"
    expected_url = "http://kc.test:8180/auth/realms/openfoundry/protocol/openid-connect/token"
    assert cfg.token_url == expected_url
    assert cfg.client_id == "ct-bridge"
    assert cfg.of_port == 5433
    assert cfg.of_user == "ct_reconcile"
    assert cfg.tenant == "ct"
    assert cfg.batch_size == 1000
    text = repr(cfg)
    for secret in (SECRET, RECON_PASSWORD, APP_PASSWORD):
        assert secret not in text


def test_a_missing_required_variable_exits_2_and_names_only_the_variable() -> None:
    env = {key: value for key, value in ENV.items() if key != "CT_BRIDGE_CLIENT_SECRET"}
    with pytest.raises(BridgeFailure) as caught:
        load_config(env)
    assert caught.value.code == USAGE
    assert "CT_BRIDGE_CLIENT_SECRET" in caught.value.message


def test_a_batch_size_above_the_route_limit_is_a_usage_error() -> None:
    with pytest.raises(BridgeFailure) as caught:
        load_config(ENV, batch_size=1001)
    assert caught.value.code == USAGE


# --- U21-U23: sync on the fixture ---------------------------------------------------------------


def test_u21_first_run_loads_the_fixture_and_reconciles_clean(rig: Rig) -> None:
    result = cli(rig)
    assert result.code == OK, result.err
    assert "objects created=10301 updated=0 unchanged=0 held_back=0" in result.out
    assert "links: created=17288 updated=0 unchanged=0" in result.out
    assert "tuples: written=10300 deleted=0" in result.out
    assert "reconcile: clean" in result.out
    assert len(rig.api.objects) == 10301
    assert len(rig.api.links) == 17288
    assert len(rig.openfga.tuples) == 10300


def test_u21_every_object_batch_is_posted_before_every_link_batch(rig: Rig) -> None:
    assert cli(rig).code == OK
    phases = [
        "o" if body["operations"][0]["op"] == "upsertObject" else "l" for body in bulk_bodies(rig)
    ]
    assert phases.count("o") == 11 and phases.count("l") == 18
    assert phases == sorted(phases, key=lambda phase: phase == "l")


def test_u22_second_run_changes_nothing(rig: Rig) -> None:
    assert cli(rig).code == OK
    result = cli(rig)
    assert result.code == OK
    assert "objects created=0 updated=0 unchanged=10301 held_back=0" in result.out
    assert "links: created=0 updated=0 unchanged=17288" in result.out
    assert "tuples: written=0 deleted=0" in result.out


def test_u23_one_changed_and_rehashed_row_is_one_update(rig: Rig) -> None:
    assert cli(rig).code == OK
    supplier = first_id(rig, "supplier")
    row = rig.ont.row("supplier", supplier)
    row["name"] = "Renamed Supplier"
    rehash("supplier", row)
    result = cli(rig)
    assert result.code == OK
    assert "objects created=0 updated=1 unchanged=10300 held_back=0" in result.out
    assert "links: created=0 updated=0 unchanged=17288" in result.out


# --- U24: integrity ----------------------------------------------------------------------------


def test_u24_a_hash_mismatch_stops_the_run_before_the_row_is_sent(rig: Rig) -> None:
    bad = str(list(rig.ont.objects("invoice"))[1000]["id"])
    rig.ont.row("invoice", bad)["amount_eur"] = Decimal("999999.99")  # no rehash
    result = cli(rig)
    assert result.code == INTEGRITY
    assert ("Invoice", bad) not in rig.api.objects
    assert not any(stored_type == "Payment" for stored_type, _ in rig.api.objects)
    assert ("Organization", ORG) in rig.api.objects
    assert "Invoice" in result.err and "HASH_MISMATCH" in result.err
    assert bad not in result.err and bad not in result.out
    assert "999999.99" not in result.err


# --- U25: write-back hold-back (owner decision 2) ----------------------------------------------


def _invoice_with_action_hold(rig: Rig) -> tuple[str, bool]:
    """Loads the fixture, then an action holds the first invoice in open-foundry only."""
    assert cli(rig).code == OK
    invoice = first_id(rig, "invoice")
    ont_on_hold = bool(rig.ont.row("invoice", invoice)["on_hold"])
    rig.api.objects[("Invoice", invoice)]["onHold"] = not ont_on_hold
    return invoice, ont_on_hold


def test_u25a_an_action_hold_on_an_unchanged_row_is_pending_write_back(rig: Rig) -> None:
    invoice, ont_on_hold = _invoice_with_action_hold(rig)
    result = cli(rig)
    assert result.code == OK
    assert "held_back=0" in result.out
    assert "pending_write_back=1" in result.out
    assert "reconcile: clean" in result.out
    assert rig.api.objects[("Invoice", invoice)]["onHold"] is (not ont_on_hold)


def test_u25b_a_changed_ont_row_does_not_overwrite_an_action_hold(rig: Rig) -> None:
    invoice, _ = _invoice_with_action_hold(rig)
    before = dict(rig.api.objects[("Invoice", invoice)])
    row = rig.ont.row("invoice", invoice)
    row["outstanding_eur"] = Decimal(str(row["outstanding_eur"])) + Decimal("5.00")
    rehash("invoice", row)
    result = cli(rig)
    assert result.code == OK
    assert "held_back=1" in result.out
    assert "reconcile: clean" in result.out
    assert rig.api.objects[("Invoice", invoice)] == before  # not posted
    assert invoice in result.err  # the held keys are reported (owner decision 2)


def test_u25c_ont_wins_overrides_the_hold(rig: Rig) -> None:
    invoice, ont_on_hold = _invoice_with_action_hold(rig)
    row = rig.ont.row("invoice", invoice)
    row["outstanding_eur"] = Decimal(str(row["outstanding_eur"])) + Decimal("5.00")
    rehash("invoice", row)
    result = cli(rig, "--ont-wins")
    assert result.code == OK
    assert "objects created=0 updated=1 unchanged=10300 held_back=0" in result.out
    assert "reconcile: clean" in result.out
    assert rig.api.objects[("Invoice", invoice)]["onHold"] is bool(ont_on_hold)


def test_a_source_status_change_is_sent_when_no_action_touched_open_foundry(rig: Rig) -> None:
    # (a) the ERP changes a PO status; open-foundry holds what was sent, so nothing is held back
    assert cli(rig).code == OK
    order = first_id(rig, "purchase_order")
    row = rig.ont.row("purchase_order", order)
    row["status"] = "APPROVED" if row["status"] != "APPROVED" else "CLOSED"
    rehash("purchase_order", row)
    result = cli(rig)
    assert result.code == OK, result.err
    assert "objects created=0 updated=1 unchanged=10300 held_back=0" in result.out
    assert "reconcile: clean" in result.out
    assert rig.api.objects[("PurchaseOrder", order)]["status"] == row["status"]


def test_a_released_hold_is_sent_when_no_action_touched_open_foundry(rig: Rig) -> None:
    # (b) ont releases an invoice hold; open-foundry still holds what was sent, so it is sent
    assert cli(rig).code == OK
    invoice = next(str(row["id"]) for row in rig.ont.objects("invoice") if row["on_hold"])
    row = rig.ont.row("invoice", invoice)
    row["on_hold"] = False
    row["hold_comment"] = None
    rehash("invoice", row)
    result = cli(rig)
    assert result.code == OK, result.err
    assert "objects created=0 updated=1 unchanged=10300 held_back=0" in result.out
    assert "reconcile: clean" in result.out
    assert rig.api.objects[("Invoice", invoice)]["onHold"] is False


def test_a_row_with_an_uncanonicalisable_open_foundry_value_is_held(rig: Rig) -> None:
    # (f) open-foundry holds text in the onHold Boolean; the row cannot be hashed, so it is held
    assert cli(rig).code == OK
    invoice = first_id(rig, "invoice")
    rig.api.objects[("Invoice", invoice)]["onHold"] = "maybe"
    before = dict(rig.api.objects[("Invoice", invoice)])
    row = rig.ont.row("invoice", invoice)
    row["outstanding_eur"] = Decimal(str(row["outstanding_eur"])) + Decimal("5.00")
    rehash("invoice", row)
    result = cli(rig)
    assert result.code == OK, result.err
    assert "held_back=1" in result.out
    assert rig.api.objects[("Invoice", invoice)] == before
    assert invoice in result.err


def test_a_first_load_holds_nothing_back(rig: Rig) -> None:
    result = cli(rig)
    assert "held_back=0" in result.out
    assert "warning" not in result.err


# --- U26: refusals -----------------------------------------------------------------------------


def test_u26_a_refused_batch_exits_3_and_names_the_issue_without_keys_or_values(
    rig: Rig,
) -> None:
    refuse = RefuseNth(
        rig.router,
        5,
        error_response(
            400,
            "VALIDATION_ERROR",
            errors=[(-1, "INVALID_ID", "batchId"), (3, "REQUIRED", "amountEur")],
        ),
    )
    result = cli(rig, transport=refuse)
    assert result.code == REFUSED
    op = refuse.bodies[4]["operations"][3]
    assert f"index 3: {op['type']}.amountEur REQUIRED" in result.err
    assert "index -1 (batch-level): INVALID_ID batchId" in result.err
    assert "refused: HTTP 400 VALIDATION_ERROR" in result.err
    assert op["id"] not in result.err
    assert SECRET not in result.err


def test_u26_show_keys_prints_keys_except_for_employee_and_email(rig: Rig) -> None:
    refuse = RefuseNth(
        rig.router, 5, error_response(400, "VALIDATION_ERROR", errors=[(3, "REQUIRED", "x")])
    )
    result = cli(rig, "--show-keys", transport=refuse)
    op = refuse.bodies[4]["operations"][3]
    assert result.code == REFUSED
    assert op["id"] in result.err


def test_describe_issue_handles_the_batch_level_index_and_out_of_range() -> None:
    assert describe_issue((), -1, "INVALID_ID", "batchId", show_keys=False) == (
        "index -1 (batch-level): INVALID_ID batchId"
    )
    op = {"op": "upsertObject", "type": "Supplier", "id": "sup.fixture.000001", "properties": {}}
    assert describe_issue((op,), 7, "REQUIRED", None, show_keys=False) == (
        "index 7 (batch-level): REQUIRED"
    )


def test_describe_issue_never_shows_an_employee_or_email_key() -> None:
    employee = {
        "op": "upsertObject",
        "type": "Employee",
        "id": "emp.fixture.000001",
        "properties": {},
    }
    assert describe_issue((employee,), 0, "REQUIRED", "userCode", show_keys=True) == (
        "index 0: Employee.userCode REQUIRED"
    )
    supplier = {
        "op": "upsertObject",
        "type": "Supplier",
        "id": "sup.fixture.000001",
        "properties": {},
    }
    assert describe_issue((supplier,), 0, "REQUIRED", "name", show_keys=True) == (
        "index 0: Supplier.name REQUIRED key sup.fixture.000001"
    )
    link = {"op": "upsertLink", "linkType": "CreatedBy", "from": "po.a", "to": "emp.b"}
    assert "emp.b" not in describe_issue((link,), 0, "CARDINALITY_VIOLATION", None, True)


def test_an_exhausted_retry_budget_exits_3(rig: Rig) -> None:
    result = cli(rig, transport=AlwaysUnavailable(rig.router))
    assert result.code == REFUSED
    assert "HTTP status 503" in result.err
    assert SECRET not in result.err


def test_a_refused_token_exits_5_and_the_secret_is_not_printed(rig: Rig) -> None:
    result = cli(rig, env={**ENV, "CT_BRIDGE_CLIENT_SECRET": "WRONG-sentinel"})
    assert result.code == AUTH
    assert "WRONG-sentinel" not in result.err and SECRET not in result.err
    assert not rig.api.requests


# --- U27: --check --------------------------------------------------------------------------------


def test_u27_check_reads_and_writes_nothing(rig: Rig) -> None:
    assert cli(rig).code == OK
    posts = len(rig.api.requests)
    fga_calls = len(rig.openfga.calls)
    keycloak_calls = len(rig.keycloak.calls)
    result = cli(rig, "--check")
    assert result.code == OK
    assert "reconcile: clean" in result.out
    assert "objects created" not in result.out
    assert len(rig.api.requests) == posts
    assert len(rig.keycloak.calls) == keycloak_calls
    assert not any(call.url.endswith("/write") for call in rig.openfga.calls[fga_calls:])


def test_check_on_an_empty_foundry_is_not_clean_and_exits_1(rig: Rig) -> None:
    result = cli(rig, "--check")
    assert result.code == NOT_CLEAN
    assert "reconcile: not clean" in result.out
    assert not rig.api.requests


def test_no_reconcile_skips_the_reconciliation_line(rig: Rig) -> None:
    result = cli(rig, "--no-reconcile")
    assert result.code == OK
    assert "reconcile:" not in result.out


def test_check_and_no_reconcile_together_is_a_usage_error(rig: Rig) -> None:
    result = cli(rig, "--check", "--no-reconcile")
    assert result.code == USAGE
    assert not rig.api.requests


def test_an_unknown_flag_is_a_usage_error(rig: Rig) -> None:
    result = cli(rig, "--nonsense")
    assert result.code == USAGE


# --- U28: configuration failures reach the operator without a secret -------------------------


def test_u28_a_missing_secret_exits_2_before_any_request(rig: Rig) -> None:
    env = {key: value for key, value in ENV.items() if key != "CT_BRIDGE_CLIENT_SECRET"}
    result = cli(rig, env=env)
    assert result.code == USAGE
    assert "CT_BRIDGE_CLIENT_SECRET" in result.err
    assert not rig.api.requests and not rig.keycloak.calls


def test_u28_a_batch_size_of_1001_exits_2(rig: Rig) -> None:
    result = cli(rig, "--batch-size", "1001")
    assert result.code == USAGE
    assert not rig.api.requests


# --- U29-U30: deletes and soft deletes -------------------------------------------------------


def test_u29_a_row_deleted_from_ont_is_soft_deleted_and_loses_its_tuple(rig: Rig) -> None:
    # Phase 3 (spec 6.2): the delete phase removes the open-foundry row, so the run is clean.
    assert cli(rig).code == OK
    victim = first_id(rig, "invoice")
    rig.ont.delete("invoice", victim)
    assert tuple_key("invoice", victim) in rig.openfga.tuples
    result = cli(rig)
    assert result.code == OK
    assert "bridge deletes: objects=1 " in result.out
    assert "tuples: written=0 deleted=1" in result.out
    assert tuple_key("invoice", victim) not in rig.openfga.tuples
    assert rig.api.objects[("Invoice", victim)]["__deleted"] is True


def test_u30_a_soft_deleted_object_is_revived_by_the_next_run(rig: Rig) -> None:
    assert cli(rig).code == OK
    supplier = first_id(rig, "supplier")
    rig.api.objects[("Supplier", supplier)]["__deleted"] = True
    result = cli(rig)
    assert result.code == OK
    assert "objects created=0 updated=1 unchanged=10300 held_back=0" in result.out
    assert "reconcile: clean" in result.out


# --- the org set comes from the rows too (core-build gap) ---------------------------------------


def test_a_row_whose_org_is_not_in_the_organization_table_converges(rig: Rig) -> None:
    template = dict(next(rig.ont.objects("invoice")))
    row = {**template, "id": "inv.fixture.900001", "org_id": "org.other.fixture"}
    rehash("invoice", row)
    rig.ont.tables["invoice"].append(row)
    first = cli(rig)
    assert first.code == OK, first.err
    assert ("organization:org.other.fixture", "org", "invoice:inv.fixture.900001") in (
        rig.openfga.tuples
    )
    second = cli(rig)
    assert second.code == OK
    assert "tuples: written=0 deleted=0" in second.out


def test_the_run_id_appears_in_the_summary_line(rig: Rig) -> None:
    result = cli(rig, "--no-reconcile")
    assert "bridge br-test-0001: objects" in result.out
    assert "bridge seconds:" in result.out
    assert "ops_per_second=" in result.out


def test_the_held_keys_line_names_only_write_back_types(rig: Rig) -> None:
    invoice, _ = _invoice_with_action_hold(rig)
    row = rig.ont.row("invoice", invoice)
    row["outstanding_eur"] = Decimal(str(row["outstanding_eur"])) + Decimal("1.00")
    rehash("invoice", row)
    result = cli(rig)
    assert "Invoice" in result.err
    assert "Supplier" not in result.err
