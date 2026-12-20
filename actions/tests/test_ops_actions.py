"""Triage and clock writes of the action service (PHASE_6_PLAN W4, task 6.1).

Each write is one ont.action row (TRIAGE_ASSIGN, TRIAGE_SNOOZE, TRIAGE_DISMISS, CLOCK_SET) that is
EXECUTED at once, with its audit row from the single audit writer. A refused write is a REFUSED
action row with its refusal audit row. No outbox row, no ERPNext call.

The pure tests cover the request parsing, the authority of each operation and the HTTP answers (the
database functions are replaced by recorders). The live tests write to the scratch database as
ct_actions and read the rows back; they are skipped without CT_ACTIONS_SCRATCH=1 (conftest.py).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from doubles import FakeErp, FakeSpec
from fastapi.testclient import TestClient
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions import api, ops_actions
from ct_actions.audit_writer import verify_chain
from ct_actions.authority import ActionType, load_persons
from ct_actions.config import ConfigError, Settings
from ct_actions.db import connect_actions, connect_owner
from ct_actions.ops_actions import (
    ClockRequest,
    InvalidRequest,
    TriageRequest,
    WriteOutcome,
)
from ct_actions.states import State

TOKEN = "sentinel-actions-token-ops-6-1"  # noqa: S105 (a test double, not a credential)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
EXC = "exc.r1.tri.example1"
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
Conn = psycopg.Connection[tuple[object, ...]]

USERS = [
    {"user_code": "ana.clerk", "roles": ["AP_CLERK"], "limit_eur": 5000, "enabled": True},
    {"user_code": "mia.manager", "roles": ["AP_MANAGER"], "limit_eur": 25000, "enabled": True},
    {"user_code": "ben.buyer", "roles": ["BUYER"], "limit_eur": 20000, "enabled": True},
    {"user_code": "sam.approver", "roles": ["APPROVER"], "limit_eur": 1000, "enabled": True},
    {"user_code": "nora.norole", "roles": [], "limit_eur": 0, "enabled": True},
    {"user_code": "old.clerk", "roles": ["AP_CLERK"], "limit_eur": 1, "enabled": False},
]
PERSONS = load_persons({"users": USERS})


# --- request parsing ---


def _triage_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"actor_id": "ana.clerk", "exception_id": EXC, "op": "assign"}
    body.update(overrides)
    return body


def test_assign_needs_only_the_exception_the_operation_and_the_actor() -> None:
    req = ops_actions.parse_triage(_triage_body(), now=NOW)
    assert req == TriageRequest(EXC, "assign", "ana.clerk", None, None, None)


def test_snooze_needs_a_wake_time_in_the_future() -> None:
    body = _triage_body(op="snooze", until="2026-12-20T09:00:00Z", note="chasing")
    req = ops_actions.parse_triage(body, now=NOW)
    assert req.until == datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    assert req.note == "chasing"
    for bad in ("2026-12-18T09:00:00Z", "not a time", 12, None):
        with pytest.raises(InvalidRequest) as info:
            ops_actions.parse_triage(_triage_body(op="snooze", until=bad), now=NOW)
        assert info.value.field == "until", bad


def test_snooze_without_a_zone_is_refused() -> None:
    with pytest.raises(InvalidRequest) as info:
        ops_actions.parse_triage(_triage_body(op="snooze", until="2026-12-20T09:00:00"), now=NOW)
    assert info.value.field == "until"


def test_dismiss_needs_one_of_the_three_labels() -> None:
    for label in ("WITHIN_TOLERANCE", "KNOWN_SUPPLIER_PRACTICE", "DATA_ERROR"):
        req = ops_actions.parse_triage(_triage_body(op="dismiss", label=label), now=NOW)
        assert req.label == label
    for bad in (None, "OTHER", "data_error", 3):
        with pytest.raises(InvalidRequest) as info:
            ops_actions.parse_triage(_triage_body(op="dismiss", label=bad), now=NOW)
        assert info.value.field == "label", bad


def test_the_note_is_optional_text_of_at_most_2000_characters() -> None:
    assert ops_actions.parse_triage(_triage_body(note=None), now=NOW).note is None
    for bad in (7, "x" * 2001):
        with pytest.raises(InvalidRequest) as info:
            ops_actions.parse_triage(_triage_body(note=bad), now=NOW)
        assert info.value.field == "note"


@pytest.mark.parametrize(
    ("overrides", "field_name"),
    [
        ({"exception_id": "bad id!"}, "exception_id"),
        ({"exception_id": 5}, "exception_id"),
        ({"exception_id": None}, "exception_id"),
        ({"op": "delete"}, "op"),
        ({"op": None}, "op"),
        ({"actor_id": "  "}, "actor_id"),
        ({"actor_id": None}, "actor_id"),
    ],
)
def test_a_bad_triage_field_is_named_and_never_valued(
    overrides: dict[str, Any], field_name: str
) -> None:
    body = _triage_body(**overrides)
    with pytest.raises(InvalidRequest) as info:
        ops_actions.parse_triage(body, now=NOW)
    assert info.value.field == field_name
    assert "bad id" not in str(info.value)


def test_a_clock_freeze_takes_no_value_and_an_advance_takes_whole_days() -> None:
    freeze = ops_actions.parse_clock({"actor_id": "mia.manager", "op": "freeze"})
    assert freeze == ClockRequest("freeze", "mia.manager", None)
    advance = ops_actions.parse_clock({"actor_id": "mia.manager", "op": "advance", "value": 7})
    assert advance == ClockRequest("advance", "mia.manager", 7)


@pytest.mark.parametrize(
    ("body", "field_name"),
    [
        ({"actor_id": "mia.manager", "op": "stop"}, "op"),
        ({"actor_id": "mia.manager", "op": "advance"}, "value"),
        ({"actor_id": "mia.manager", "op": "advance", "value": 0}, "value"),
        ({"actor_id": "mia.manager", "op": "advance", "value": 3651}, "value"),
        ({"actor_id": "mia.manager", "op": "advance", "value": "7"}, "value"),
        ({"actor_id": "mia.manager", "op": "advance", "value": True}, "value"),
        ({"actor_id": "mia.manager", "op": "freeze", "value": 7}, "value"),
        ({"actor_id": " ", "op": "freeze"}, "actor_id"),
    ],
)
def test_a_bad_clock_request_is_named(body: dict[str, Any], field_name: str) -> None:
    with pytest.raises(InvalidRequest) as info:
        ops_actions.parse_clock(body)
    assert info.value.field == field_name


def test_the_operations_map_to_their_action_type_and_status() -> None:
    assert ops_actions.TRIAGE_OPS == {
        "assign": ("TRIAGE_ASSIGN", "ASSIGNED"),
        "snooze": ("TRIAGE_SNOOZE", "SNOOZED"),
        "dismiss": ("TRIAGE_DISMISS", "DISMISSED"),
    }


# --- authority ---


@pytest.mark.parametrize(
    ("actor", "code"),
    [
        ("assistant", "not_a_person"),
        ("", "not_a_person"),
        ("ghost.user", "unknown_person"),
        ("old.clerk", "disabled_person"),
        ("nora.norole", "role_missing"),
        ("sam.approver", "role_missing"),
    ],
)
def test_a_person_without_a_triage_role_is_refused_by_its_fixed_code(actor: str, code: str) -> None:
    assert ops_actions.actor_refusal(actor, PERSONS, ops_actions.TRIAGE_ROLES) == code


@pytest.mark.parametrize("actor", ["ana.clerk", "mia.manager", "ben.buyer"])
def test_clerks_managers_and_buyers_may_triage(actor: str) -> None:
    assert ops_actions.actor_refusal(actor, PERSONS, ops_actions.TRIAGE_ROLES) is None


def test_a_clock_change_needs_an_admin_who_is_an_enabled_person() -> None:
    admins = frozenset({"mia.manager", "old.clerk"})
    assert ops_actions.clock_refusal("mia.manager", admins, PERSONS) is None
    assert ops_actions.clock_refusal("ana.clerk", admins, PERSONS) == "NOT_CLOCK_ADMIN"
    assert ops_actions.clock_refusal("old.clerk", admins, PERSONS) == "disabled_person"


def test_the_clock_admins_come_from_the_environment_with_mia_as_the_default() -> None:
    assert ops_actions.clock_admins({}) == frozenset({"mia.manager"})
    assert ops_actions.clock_admins({"CT_CLOCK_ADMINS": "  "}) == frozenset({"mia.manager"})
    assert ops_actions.clock_admins({"CT_CLOCK_ADMINS": " a.one , b.two,,"}) == frozenset(
        {"a.one", "b.two"}
    )


def test_a_closed_exception_cannot_be_triaged_again() -> None:
    for status in ("DISMISSED", "RESOLVED"):
        assert (
            ops_actions.triage_refusal("assign", "ana.clerk", status, PERSONS) == "EXCEPTION_CLOSED"
        )
    assert ops_actions.triage_refusal("snooze", "ana.clerk", "ASSIGNED", PERSONS) is None
    assert ops_actions.triage_refusal("dismiss", "ana.clerk", "SNOOZED", PERSONS) is None


# --- HTTP answers (the database functions are recorded, not run) ---


class DummyConn:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


@dataclass
class Recorder:
    triage_calls: list[tuple[TriageRequest, dict[str, Any]]] = field(default_factory=list)
    clock_calls: list[tuple[ClockRequest, dict[str, Any]]] = field(default_factory=list)
    conns: list[DummyConn] = field(default_factory=list)
    triage_result: object = None
    clock_result: object = None


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()

    def fake_triage(conn: object, req: TriageRequest, **kwargs: Any) -> WriteOutcome:
        rec.triage_calls.append((req, kwargs))
        return _answer(rec.triage_result, "act.ct.triage1")

    def fake_clock(conn: object, req: ClockRequest, **kwargs: Any) -> WriteOutcome:
        rec.clock_calls.append((req, kwargs))
        return _answer(rec.clock_result, "act.ct.clock1")

    monkeypatch.setattr(ops_actions, "triage", fake_triage)
    monkeypatch.setattr(ops_actions, "clock", fake_clock)
    return rec


def _answer(scripted: object, action_id: str) -> WriteOutcome:
    if isinstance(scripted, BaseException):
        raise scripted
    if isinstance(scripted, WriteOutcome):
        return scripted
    return WriteOutcome(action_id, State.EXECUTED, "allowed", "aud.ct.1")


@pytest.fixture
def client(recorder: Recorder) -> Iterator[TestClient]:
    def open_conn() -> DummyConn:
        conn = DummyConn()
        recorder.conns.append(conn)
        return conn

    app = api.create_app(
        Settings(actions_token=TOKEN),
        conn_factory=open_conn,  # type: ignore[arg-type]
        erp=FakeErp(),
        registry={ActionType.HOLD_INVOICE: FakeSpec()},
        org_id=ORG_ID,
    )
    with TestClient(app) as test_client:
        yield test_client


def _post(client: TestClient, path: str, body: object, *, auth: bool = True) -> Any:
    headers = dict(AUTH) if auth else {}
    return client.post(path, json=body, headers=headers)


def test_a_triage_needs_the_bearer(client: TestClient, recorder: Recorder) -> None:
    response = _post(client, "/triage", _triage_body(), auth=False)
    assert response.status_code == 401
    assert response.json() == {"status": "refused", "reason_code": "UNAUTHENTICATED"}
    assert recorder.triage_calls == []


def test_a_triage_must_be_json_and_under_the_body_limit(
    client: TestClient, recorder: Recorder
) -> None:
    text = client.post("/triage", content=b"{}", headers={**AUTH, "Content-Type": "text/plain"})
    assert text.status_code == 415
    big = client.post(
        "/triage",
        content=b'{"x": "' + b"a" * api.MAX_BODY_BYTES + b'"}',
        headers={**AUTH, "Content-Type": "application/json"},
    )
    assert big.status_code == 413
    assert recorder.triage_calls == []


def test_a_triage_body_that_is_not_an_object_is_422(client: TestClient) -> None:
    response = client.post(
        "/triage", content=b"[1, 2]", headers={**AUTH, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": "body",
    }


def test_an_invalid_triage_field_is_422_with_its_name_and_nothing_runs(
    client: TestClient, recorder: Recorder
) -> None:
    response = _post(client, "/triage", _triage_body(op="explode"))
    assert response.status_code == 422
    assert response.json()["field"] == "op"
    assert recorder.triage_calls == []


def test_an_executed_triage_is_200_with_the_action_and_the_audit_id(
    client: TestClient, recorder: Recorder
) -> None:
    response = _post(client, "/triage", _triage_body())
    assert response.status_code == 200
    assert response.json() == {
        "status": "executed",
        "action_id": "act.ct.triage1",
        "state": "EXECUTED",
        "reason_code": "allowed",
        "audit_id": "aud.ct.1",
    }
    req, kwargs = recorder.triage_calls[0]
    assert req.actor == "ana.clerk" and req.exception_id == EXC
    assert kwargs["org_id"] == ORG_ID
    assert recorder.conns[0].closed == 1


def test_a_refused_triage_is_409_with_the_reason_and_its_audit_id(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.triage_result = WriteOutcome(
        "act.ct.triage2", State.REFUSED, "ROLE_MISSING", "aud.ct.2"
    )
    response = _post(client, "/triage", _triage_body())
    assert response.status_code == 409
    assert response.json() == {
        "status": "refused",
        "action_id": "act.ct.triage2",
        "state": "REFUSED",
        "reason_code": "ROLE_MISSING",
        "audit_id": "aud.ct.2",
    }


def test_an_unknown_exception_is_404_without_its_id(client: TestClient, recorder: Recorder) -> None:
    recorder.triage_result = LookupError("no exception exc.r1.secret-id")
    response = _post(client, "/triage", _triage_body())
    assert response.status_code == 404
    assert response.json() == {"status": "refused", "reason_code": "EXCEPTION_NOT_FOUND"}
    assert "secret-id" not in response.text
    assert recorder.conns[0].closed == 1


def test_an_unexpected_failure_is_a_generic_500_and_the_text_is_not_echoed(
    client: TestClient, recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder.triage_result = RuntimeError(
        "SELECT pg_secret FROM ops.exception_triage sentinel-7731"
    )
    response = _post(client, "/triage", _triage_body())
    assert response.status_code == 500
    body = response.json()
    assert body["reason_code"] == "INTERNAL_ERROR"
    assert "sentinel-7731" not in response.text
    assert "sentinel-7731" not in caplog.text
    assert recorder.conns[0].closed == 1


def test_a_clock_freeze_and_advance_reach_the_write_with_the_admins(
    client: TestClient, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CT_CLOCK_ADMINS", "mia.manager, ana.clerk")
    response = _post(client, "/clock", {"actor_id": "mia.manager", "op": "advance", "value": 7})
    assert response.status_code == 200
    assert response.json()["action_id"] == "act.ct.clock1"
    req, kwargs = recorder.clock_calls[0]
    assert req == ClockRequest("advance", "mia.manager", 7)
    assert kwargs["admins"] == frozenset({"mia.manager", "ana.clerk"})
    assert kwargs["org_id"] == ORG_ID

    frozen = _post(client, "/clock", {"actor_id": "mia.manager", "op": "freeze"})
    assert frozen.status_code == 200
    assert recorder.clock_calls[1][0] == ClockRequest("freeze", "mia.manager", None)


def test_a_clock_refusal_is_409_and_a_bad_clock_body_is_422(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.clock_result = WriteOutcome(
        "act.ct.clock2", State.REFUSED, "NOT_CLOCK_ADMIN", "aud.ct.3"
    )
    refused = _post(client, "/clock", {"actor_id": "ana.clerk", "op": "freeze"})
    assert refused.status_code == 409
    assert refused.json()["reason_code"] == "NOT_CLOCK_ADMIN"
    bad = _post(client, "/clock", {"actor_id": "mia.manager", "op": "advance"})
    assert bad.status_code == 422
    assert bad.json()["field"] == "value"


def test_the_clock_admins_default_to_mia_when_the_variable_is_absent(
    client: TestClient, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CT_CLOCK_ADMINS", raising=False)
    _post(client, "/clock", {"actor_id": "mia.manager", "op": "freeze"})
    assert recorder.clock_calls[0][1]["admins"] == frozenset({"mia.manager"})


def test_the_routes_refuse_to_build_without_a_token() -> None:
    with pytest.raises(ConfigError, match="ACTIONS_TOKEN"):
        api.create_app(
            Settings(actions_token=""),
            conn_factory=DummyConn,  # type: ignore[arg-type]
            erp=FakeErp(),
            registry={},
            org_id=ORG_ID,
        )


# --- live: the scratch database, as ct_actions ---


@pytest.fixture
def conn(live_settings: Settings) -> Iterator[Conn]:
    connection = connect_actions(replace(live_settings))
    try:
        yield connection
    finally:
        connection.close()


def _scalar(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(sql, params).fetchone()
    conn.commit()
    assert row is not None
    return row[0]


def _seed_exception(live_settings: Settings, suffix: str) -> str:
    """One OPEN exception on a new supplier, written as the owner (the seed does the same)."""
    exc_id = f"exc.r1.tri{suffix}"
    supplier = f"sup.tri.{suffix}"
    owner = connect_owner(live_settings)
    try:
        owner.execute(
            "INSERT INTO ont.supplier (id, _src_system, _src_record_id, _load_id, _loaded_at,"
            " _ont_hash, org_id, vendor_code, name, blocked_for_invoices)"
            " VALUES (%s, 'ct', %s, 'load-test', now(), repeat('b', 64), %s, %s, 'Triage supplier',"
            " false) ON CONFLICT DO NOTHING",
            (supplier, supplier, ORG_ID, supplier),
        )
        owner.execute(
            "INSERT INTO ont.exception (id, _src_system, _src_record_id, _load_id, _loaded_at,"
            " _ont_hash, org_id, rule_id, rule_version, status, severity, subject_key,"
            " value_at_risk_eur, supplier_id)"
            " VALUES (%s, 'ct', %s, 'load-test', now(), repeat('c', 64), %s, 'R1', 'R1-1', 'OPEN',"
            " 'HIGH', %s, 100.00, %s) ON CONFLICT DO NOTHING",
            (exc_id, exc_id, ORG_ID, supplier, supplier),
        )
        owner.commit()
    finally:
        owner.close()
    return exc_id


def _seed_clock(live_settings: Settings) -> None:
    owner = connect_owner(live_settings)
    try:
        owner.execute(
            "INSERT INTO ops.clock (id, as_of, mode, step_seconds, updated_run_id, updated_at)"
            " VALUES ('main', '2026-12-01T00:00:00Z', 'STEPPING', 604800, NULL, now())"
            " ON CONFLICT (id) DO NOTHING"
        )
        owner.commit()
    finally:
        owner.close()


def _action_count(conn: Conn) -> int:
    return int(str(_scalar(conn, "SELECT count(*) FROM ont.action")))


@LIVE
def test_an_assign_moves_the_exception_and_writes_one_action_and_one_audit_row(
    conn: Conn, live_settings: Settings
) -> None:
    exc = _seed_exception(live_settings, "a1")
    out = ops_actions.triage(
        conn, TriageRequest(exc, "assign", "ana.clerk", None, None, None), org_id=ORG_ID
    )
    assert out.state is State.EXECUTED
    assert out.reason == "allowed"
    assert out.audit_id is not None
    assert _scalar(conn, "SELECT status FROM ont.exception WHERE id = %s", (exc,)) == "ASSIGNED"
    action = conn.execute(
        "SELECT state, action_type, requester_id, exception_id FROM ont.action WHERE id = %s",
        (out.action_id,),
    ).fetchone()
    conn.commit()
    assert action == ("EXECUTED", "TRIAGE_ASSIGN", "ana.clerk", exc)
    assert (
        _scalar(
            conn, "SELECT count(*) FROM ont.audit_record WHERE action_key = %s", (out.action_id,)
        )
        == 1
    )
    assert (
        _scalar(conn, "SELECT count(*) FROM ops.outbox WHERE action_id = %s", (out.action_id,)) == 0
    )
    triage = conn.execute(
        "SELECT owner, last_action_id, snoozed_until FROM ops.exception_triage"
        " WHERE exception_id = %s",
        (exc,),
    ).fetchone()
    conn.commit()
    assert triage == ("ana.clerk", out.action_id, None)


@LIVE
def test_a_snooze_sets_the_wake_time_and_keeps_the_owner(
    conn: Conn, live_settings: Settings
) -> None:
    exc = _seed_exception(live_settings, "s1")
    ops_actions.triage(
        conn, TriageRequest(exc, "assign", "ana.clerk", None, None, None), org_id=ORG_ID
    )
    until = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
    out = ops_actions.triage(
        conn, TriageRequest(exc, "snooze", "mia.manager", None, until, "waiting"), org_id=ORG_ID
    )
    assert out.state is State.EXECUTED
    assert _scalar(conn, "SELECT status FROM ont.exception WHERE id = %s", (exc,)) == "SNOOZED"
    row = conn.execute(
        "SELECT owner, snoozed_until, note FROM ops.exception_triage WHERE exception_id = %s",
        (exc,),
    ).fetchone()
    conn.commit()
    assert row is not None
    assert row[0] == "ana.clerk"
    assert row[1] == until
    assert row[2] == "waiting"


@LIVE
def test_a_dismiss_closes_the_exception_and_a_later_triage_is_refused_and_audited(
    conn: Conn, live_settings: Settings
) -> None:
    exc = _seed_exception(live_settings, "d1")
    done = ops_actions.triage(
        conn,
        TriageRequest(exc, "dismiss", "mia.manager", "DATA_ERROR", None, "bad master data"),
        org_id=ORG_ID,
    )
    assert done.state is State.EXECUTED
    assert _scalar(conn, "SELECT status FROM ont.exception WHERE id = %s", (exc,)) == "DISMISSED"
    count_before = _action_count(conn)

    again = ops_actions.triage(
        conn, TriageRequest(exc, "assign", "ana.clerk", None, None, None), org_id=ORG_ID
    )
    assert again.state is State.REFUSED
    assert again.reason == "EXCEPTION_CLOSED"
    assert again.audit_id is not None
    assert _scalar(conn, "SELECT status FROM ont.exception WHERE id = %s", (exc,)) == "DISMISSED"
    assert _action_count(conn) == count_before + 1
    refused_state = _scalar(conn, "SELECT state FROM ont.action WHERE id = %s", (again.action_id,))
    assert refused_state == "REFUSED"


@LIVE
def test_a_person_without_a_triage_role_is_refused_and_the_exception_stays_open(
    conn: Conn, live_settings: Settings
) -> None:
    exc = _seed_exception(live_settings, "r1")
    out = ops_actions.triage(
        conn, TriageRequest(exc, "assign", "sam.approver", None, None, None), org_id=ORG_ID
    )
    assert out.state is State.REFUSED
    assert out.reason == "role_missing"
    assert _scalar(conn, "SELECT status FROM ont.exception WHERE id = %s", (exc,)) == "OPEN"
    assert (
        _scalar(conn, "SELECT count(*) FROM ops.exception_triage WHERE exception_id = %s", (exc,))
        == 0
    )


@LIVE
def test_an_unknown_exception_raises_lookup_and_writes_nothing(conn: Conn) -> None:
    before = _action_count(conn)
    with pytest.raises(LookupError):
        ops_actions.triage(
            conn,
            TriageRequest("exc.r1.tri-missing", "assign", "ana.clerk", None, None, None),
            org_id=ORG_ID,
        )
    assert _action_count(conn) == before


@LIVE
def test_the_clock_advances_freezes_refuses_a_non_admin_and_the_chain_verifies(
    conn: Conn, live_settings: Settings
) -> None:
    _seed_clock(live_settings)
    admins = frozenset({"mia.manager"})
    advanced = ops_actions.clock(
        conn, ClockRequest("advance", "mia.manager", 7), org_id=ORG_ID, admins=admins
    )
    assert advanced.state is State.EXECUTED
    as_of = _scalar(conn, "SELECT as_of FROM ops.clock WHERE id = 'main'")
    assert as_of == datetime(2026, 12, 8, 0, 0, tzinfo=UTC)

    frozen = ops_actions.clock(
        conn, ClockRequest("freeze", "mia.manager", None), org_id=ORG_ID, admins=admins
    )
    assert frozen.state is State.EXECUTED
    assert _scalar(conn, "SELECT mode FROM ops.clock WHERE id = 'main'") == "FROZEN"

    refused = ops_actions.clock(
        conn, ClockRequest("freeze", "ana.clerk", None), org_id=ORG_ID, admins=admins
    )
    assert refused.state is State.REFUSED
    assert refused.reason == "NOT_CLOCK_ADMIN"
    assert _scalar(conn, "SELECT mode FROM ops.clock WHERE id = 'main'") == "FROZEN"

    action_type = _scalar(
        conn, "SELECT action_type FROM ont.action WHERE id = %s", (advanced.action_id,)
    )
    assert action_type == "CLOCK_SET"
    check = verify_chain(conn)
    assert check.ok, check.first_bad


# --- idempotent triage and clock (review finding 5, LOW) ---

DIGEST = "a" * 64
KEY = "wb-0123abcd"
IDEM = ops_actions.Idempotency(KEY, DIGEST)
TRIAGE_REQ = TriageRequest(EXC, "assign", "ana.clerk", None, None, None)
CLOCK_REQ = ClockRequest("freeze", "mia.manager", None)


class FakeRows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class LedgerConn:
    """The statements of the idempotency path: the lock, the stored ledger row, the first answer
    of an action, and the insert of a new ledger row. Anything else is a test failure."""

    def __init__(
        self,
        stored: tuple[str, str] | None = None,
        first: tuple[str, str | None, str | None] | None = None,
    ) -> None:
        self.stored = stored
        self.first = first
        self.inserted: list[tuple[Any, ...]] = []
        self.statements: list[str] = []
        self.locks: list[int] = []

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeRows:
        self.statements.append(sql)
        if "pg_advisory_xact_lock" in sql:
            self.locks.append(params[0])
            return FakeRows([])
        if sql.startswith(ops_actions.STORED_SQL):
            return FakeRows([self.stored] if self.stored is not None else [])
        if sql.startswith(ops_actions.FIRST_SQL):
            return FakeRows([self.first] if self.first is not None else [])
        if sql.startswith(ops_actions.RECORD_SQL):
            self.inserted.append(params)
            return FakeRows([])
        raise AssertionError(f"unexpected statement on the idempotency path: {sql[:50]}")


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Replaces the two writes: each records its call and answers EXECUTED with a fixed id."""
    seen: dict[str, list[Any]] = {"triage": [], "clock": []}

    def fake_triage_once(conn: object, req: TriageRequest, **kwargs: Any) -> WriteOutcome:
        seen["triage"].append(req)
        return WriteOutcome("act.ct.t1", State.EXECUTED, "allowed", "aud.ct.1")

    def fake_clock_once(conn: object, req: ClockRequest, **kwargs: Any) -> WriteOutcome:
        seen["clock"].append(req)
        return WriteOutcome("act.ct.c1", State.EXECUTED, "allowed", "aud.ct.2")

    monkeypatch.setattr(ops_actions, "_triage_once", fake_triage_once)
    monkeypatch.setattr(ops_actions, "_clock_once", fake_clock_once)
    return seen


def test_a_first_triage_with_a_key_is_written_and_its_ledger_row_recorded(
    writes: dict[str, list[Any]],
) -> None:
    conn = LedgerConn()
    outcome = ops_actions.triage(conn, TRIAGE_REQ, org_id=ORG_ID, idempotency=IDEM)
    assert outcome == WriteOutcome("act.ct.t1", State.EXECUTED, "allowed", "aud.ct.1")
    assert len(writes["triage"]) == 1
    assert conn.inserted == [(KEY, DIGEST, "act.ct.t1")]


def test_a_retry_with_the_same_key_and_body_gets_the_first_answer_and_writes_nothing(
    writes: dict[str, list[Any]],
) -> None:
    conn = LedgerConn(stored=(DIGEST, "act.ct.t1"), first=("REFUSED", "aud.ct.9", "ROLE_MISSING"))
    outcome = ops_actions.triage(conn, TRIAGE_REQ, org_id=ORG_ID, idempotency=IDEM)
    assert outcome == WriteOutcome("act.ct.t1", State.REFUSED, "ROLE_MISSING", "aud.ct.9")
    assert writes["triage"] == []
    assert conn.inserted == []


def test_a_key_reused_with_another_body_is_a_conflict_and_writes_nothing(
    writes: dict[str, list[Any]],
) -> None:
    conn = LedgerConn(stored=("b" * 64, "act.ct.t1"), first=("EXECUTED", "aud.ct.1", None))
    with pytest.raises(ops_actions.IdempotencyConflict):
        ops_actions.triage(conn, TRIAGE_REQ, org_id=ORG_ID, idempotency=IDEM)
    assert writes["triage"] == []
    assert conn.inserted == []


def test_the_key_takes_the_same_lock_as_the_webhook_path_for_the_same_id(
    writes: dict[str, list[Any]],
) -> None:
    # the webhook ledger (api.settle_submission) and this path write the same ops.webhook_request
    # key, so they must serialise on the same advisory lock (review finding 6)
    conn = LedgerConn()
    ops_actions.triage(conn, TRIAGE_REQ, org_id=ORG_ID, idempotency=IDEM)
    assert conn.locks == [api._lock_key(KEY)]


def test_a_triage_without_a_key_is_written_as_before(writes: dict[str, list[Any]]) -> None:
    conn = LedgerConn()
    outcome = ops_actions.triage(conn, TRIAGE_REQ, org_id=ORG_ID)
    assert outcome.action_id == "act.ct.t1"
    assert conn.statements == []


def test_a_retried_clock_change_gets_the_first_answer_and_is_not_applied_twice(
    writes: dict[str, list[Any]],
) -> None:
    admins = frozenset({"mia.manager"})
    first = LedgerConn()
    ops_actions.clock(first, CLOCK_REQ, org_id=ORG_ID, admins=admins, idempotency=IDEM)
    assert first.inserted == [(KEY, DIGEST, "act.ct.c1")]
    retry = LedgerConn(stored=(DIGEST, "act.ct.c1"), first=("EXECUTED", "aud.ct.2", None))
    again = ops_actions.clock(retry, CLOCK_REQ, org_id=ORG_ID, admins=admins, idempotency=IDEM)
    assert again == WriteOutcome("act.ct.c1", State.EXECUTED, "allowed", "aud.ct.2")
    assert len(writes["clock"]) == 1
    assert retry.inserted == []


def test_the_key_is_passed_to_the_write_and_a_bad_one_is_refused_by_name(
    client: TestClient, recorder: Recorder
) -> None:
    ok = client.post("/triage", json=_triage_body(), headers={**AUTH, "Idempotency-Key": "wb-abc"})
    assert ok.status_code == 200
    idem = recorder.triage_calls[0][1]["idempotency"]
    assert idem.key == "wb-abc"
    assert len(idem.digest) == 64
    bad = client.post(
        "/triage", json=_triage_body(), headers={**AUTH, "Idempotency-Key": "not a key!"}
    )
    assert bad.status_code == 422
    assert bad.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": "Idempotency-Key",
    }
    assert len(recorder.triage_calls) == 1


def test_a_triage_without_the_header_passes_no_key(client: TestClient, recorder: Recorder) -> None:
    _post(client, "/triage", _triage_body())
    assert recorder.triage_calls[0][1]["idempotency"] is None


def test_a_key_reused_with_another_body_is_409_id_reused(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.triage_result = ops_actions.IdempotencyConflict("wb-abc")
    response = client.post(
        "/triage", json=_triage_body(), headers={**AUTH, "Idempotency-Key": "wb-abc"}
    )
    assert response.status_code == 409
    assert response.json() == {"status": "refused", "reason_code": "ID_REUSED"}


def test_the_clock_takes_the_key_too(client: TestClient, recorder: Recorder) -> None:
    response = client.post(
        "/clock",
        json={"actor_id": "mia.manager", "op": "freeze"},
        headers={**AUTH, "Idempotency-Key": "wb-clock"},
    )
    assert response.status_code == 200
    assert recorder.clock_calls[0][1]["idempotency"].key == "wb-clock"
