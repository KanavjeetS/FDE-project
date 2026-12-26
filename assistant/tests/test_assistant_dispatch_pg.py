"""Opt-in native PostgreSQL dispatch races on a disposable, empty synthetic database."""

from __future__ import annotations

import hashlib
import os
import socket
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

import httpx
import psycopg
import pytest
import uvicorn
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from test_assistant_review import Erp, _run

from ct_assistant.review import (
    ActionsClient,
    ActionsUnavailable,
    Decision,
    _decision_signature,
    decide,
)
from ct_assistant.store import PgRunStore, Verdict

DSN = os.getenv("FDE_ASSISTANT_DISPATCH_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="isolated native dispatch database required")
ROOT = Path(__file__).resolve().parents[2]
LEGACY_RUN = "legacy-wire"
LEGACY_DECISION = Decision(LEGACY_RUN, "analyst.one", "approve")
LEGACY_BODY: dict[str, Any] = {
    "of_action_id": "ai-legacy-wire",
    "action_type": "OpenSupplierQuery",
    "actor_id": "analyst.one",
    "target_type": "Supplier",
    "target_key": "sup.bpi.vendorID_0555",
    "erp_name": None,
    "contract_version": 1,
    "params": {
        "subject": "Query",
        "body": "Please confirm café.",
        "draft_approved_by": "analyst.one",
    },
}


@pytest.fixture(scope="module")
def native_store() -> Iterator[PgRunStore]:
    assert DSN is not None
    config = conninfo_to_dict(DSN)
    assert config.get("host") == "127.0.0.1"
    assert config.get("hostaddr") in (None, "127.0.0.1")
    assert config.get("dbname") == "fde_assistant_dispatch_test"
    assert not config.get("service")
    assert config.get("port", "").isdigit()
    pgdata = Path(os.environ["FDE_ASSISTANT_DISPATCH_TEST_PGDATA"]).resolve(strict=True)
    nonce = os.environ["FDE_ASSISTANT_DISPATCH_TEST_NONCE"]
    assert len(nonce) >= 32
    assert (pgdata / "fde_dispatch_fixture_nonce").read_text().strip() == nonce
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert Path(conn.execute("SHOW data_directory").fetchone()[0]).resolve() == pgdata
        assert conn.execute("SELECT inet_server_addr() = inet '127.0.0.1'").fetchone()[0]
        assert conn.execute("SELECT current_database()").fetchone() == (
            "fde_assistant_dispatch_test",
        )
        assert not conn.execute("SELECT to_regnamespace('ops') IS NOT NULL").fetchone()[0]
        conn.execute("""
            CREATE ROLE ct_app NOLOGIN;
            CREATE ROLE ct_ingest NOLOGIN;
            CREATE SCHEMA ont; CREATE SCHEMA ops; CREATE SCHEMA feat;
            CREATE SCHEMA raw; CREATE SCHEMA stg; CREATE SCHEMA trainer;
            CREATE TABLE ont.exception(id text PRIMARY KEY);
            CREATE TABLE ops.exception_detail(id text);
            CREATE TABLE ops.clock(id text);
            CREATE TABLE feat.supplier_risk(id text);
            CREATE FUNCTION ops.refuse_audit_change() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'append-only'; END $$;
        """)
        conn.execute((ROOT / "infra/postgres/migrations/0015_assistant.sql").read_text())

    def connect() -> Any:
        assert DSN is not None
        connection = psycopg.connect(DSN)
        connection.execute("SET ROLE ct_assistant_log")
        connection.commit()
        return connection

    store = PgRunStore(connect)
    historical = replace(
        _run(action="NO_ACTION"), run_id="historical", exception_id=None, case_ref="history"
    )
    store.save(historical)
    assert store.decide(
        "historical", "APPROVED", Verdict("historical", "analyst.one", "approve", None, None)
    )
    with psycopg.connect(DSN, autocommit=True) as conn:
        migration = (ROOT / "infra/postgres/migrations/0018_assistant_dispatch.sql").read_text()
        conn.execute(migration)
        conn.execute(migration)  # safe reapply
    legacy = replace(
        _run(action="OpenSupplierQuery"), run_id=LEGACY_RUN, exception_id=None, case_ref="legacy"
    )
    store.save(legacy)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.assistant_run SET status='DISPATCH_PENDING' WHERE run_id=%s", (LEGACY_RUN,)
        )
        conn.execute(
            """
            INSERT INTO ops.assistant_dispatch
            (run_id,person,verdict,signature,body,state,attempt,lease_until)
            VALUES (%s,%s,'approve',%s,%s,'UNCERTAIN',1,now())
        """,
            (
                LEGACY_RUN,
                LEGACY_DECISION.person,
                _decision_signature(LEGACY_DECISION),
                Jsonb(LEGACY_BODY),
            ),
        )
        wire_migration = (
            ROOT / "infra/postgres/migrations/0019_assistant_dispatch_wire.sql"
        ).read_text()
        conn.execute(wire_migration)
        conn.execute(wire_migration)
        assert (
            conn.execute(
                "SELECT count(*) FROM ops.assistant_feedback WHERE run_id='historical'"
            ).fetchone()[0]
            == 1
        )
    assert store.get("historical").status == "APPROVED"
    assert store.dispatch(LEGACY_RUN).intent.wire_sha256 is None
    yield store


class FakeAdapter:
    """Local receipt ledger modeling the documented action service's same-body idempotency."""

    def __init__(
        self, *, precheck_gate: bool = False, submit_gate: bool = False, lose: bool = False
    ) -> None:
        self.precheck_gate = precheck_gate
        self.submit_gate = submit_gate
        self.lose = lose
        self.enter = Event()
        self.release = Event()
        self.lock = Lock()
        self.accepted: dict[str, dict[str, Any]] = {}
        self.calls = 0

    def precheck(self, action_type: str, body: dict[str, Any]) -> tuple[bool, str]:
        if self.precheck_gate:
            self.enter.set()
            assert self.release.wait(5)
        return True, ""

    def submit(self, action_type: str, body: dict[str, Any]) -> tuple[bool, str]:
        if self.submit_gate:
            self.enter.set()
            assert self.release.wait(5)
        with self.lock:
            self.calls += 1
            key = body["of_action_id"]
            previous = self.accepted.setdefault(key, dict(body))
            assert previous == body
        if self.lose:
            self.lose = False
            raise ActionsUnavailable
        return True, ""


def _seed(store: PgRunStore, id_: str) -> None:
    store.save(replace(_run(), run_id=id_, exception_id=None, case_ref=id_))


def test_native_rejection_wins_before_reservation(native_store: PgRunStore) -> None:
    store = native_store
    ident = "race-reject-first"
    _seed(store, ident)
    actions = FakeAdapter(precheck_gate=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(
            decide,
            Decision(ident, "analyst.one", "approve"),
            store=store,
            actions=actions,
            erp_names=Erp(),
        )
        assert actions.enter.wait(5)
        reject = decide(
            Decision(ident, "analyst.two", "reject", note="Reject"),
            store=store,
            actions=actions,
            erp_names=Erp(),
        )
        assert reject.status == "REJECTED"
        actions.release.set()
        assert pending.result(timeout=5).reason == "RUN_NOT_PENDING"
    assert not actions.accepted
    assert store.get(ident).status == "REJECTED"
    assert store.dispatch(ident) is None


def test_native_approval_reservation_wins_and_reject_cannot_commit(
    native_store: PgRunStore,
) -> None:
    store = native_store
    ident = "race-approve-first"
    _seed(store, ident)
    actions = FakeAdapter(submit_gate=True)
    decision = Decision(ident, "analyst.one", "approve")
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(decide, decision, store=store, actions=actions, erp_names=Erp())
        assert actions.enter.wait(5)
        assert store.get(ident).status == "DISPATCH_PENDING"
        assert (
            decide(
                Decision(ident, "analyst.two", "reject", note="Reject"),
                store=store,
                actions=actions,
                erp_names=Erp(),
            ).reason
            == "DISPATCH_RESERVED"
        )
        assert (
            decide(decision, store=store, actions=actions, erp_names=Erp()).reason
            == "DISPATCH_IN_PROGRESS"
        )
        actions.release.set()
        assert pending.result(timeout=5).status == "APPROVED"
    assert store.get(ident).status == "APPROVED"
    assert store.dispatch(ident).state == "ACCEPTED"
    assert actions.calls == 1 and len(actions.accepted) == 1


def test_native_lost_reply_and_human_identical_retry_reconcile(native_store: PgRunStore) -> None:
    store = native_store
    ident = "race-lost-reply"
    _seed(store, ident)
    actions = FakeAdapter(lose=True)
    decision = Decision(ident, "analyst.one", "approve")
    first = decide(decision, store=store, actions=actions, erp_names=Erp())
    assert first.status == "DISPATCH_PENDING"
    assert store.dispatch(ident).state == "UNCERTAIN"
    assert (
        decide(
            Decision(ident, "analyst.two", "reject", note="Reject"),
            store=store,
            actions=actions,
            erp_names=Erp(),
        ).reason
        == "DISPATCH_RESERVED"
    )
    assert (
        decide(
            Decision(ident, "analyst.one", "approve", send=True),
            store=store,
            actions=actions,
            erp_names=Erp(),
        ).reason
        == "DISPATCH_RESERVED"
    )
    assert decide(decision, store=store, actions=actions, erp_names=Erp({})).status == "APPROVED"
    assert store.dispatch(ident).attempt == 2
    assert actions.calls == 2 and len(actions.accepted) == 1
    with psycopg.connect(DSN) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s", (ident,)
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s AND verdict='reject'",
                (ident,),
            ).fetchone()[0]
            == 0
        )


def test_native_dispatch_intent_cannot_be_rewritten(native_store: PgRunStore) -> None:
    store = native_store
    ident = "race-intent"
    _seed(store, ident)
    actions = FakeAdapter(lose=True)
    assert (
        decide(
            Decision(ident, "analyst.one", "approve"), store=store, actions=actions, erp_names=Erp()
        ).status
        == "DISPATCH_PENDING"
    )
    with psycopg.connect(DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute(
                "UPDATE ops.assistant_dispatch SET person='analyst.two' WHERE run_id=%s", (ident,)
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("UPDATE ops.assistant_run SET status='REJECTED' WHERE run_id=%s", (ident,))
        conn.rollback()
    assert store.dispatch(ident).intent.verdict.person == "analyst.one"


def test_native_feedback_write_failure_rolls_back_and_reconciles(native_store: PgRunStore) -> None:
    store = native_store
    ident = "race-db-failure"
    _seed(store, ident)
    actions = FakeAdapter()
    decision = Decision(ident, "analyst.one", "approve")
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("""
            CREATE FUNCTION ops.test_refuse_feedback() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.run_id='race-db-failure' THEN
                    RAISE EXCEPTION 'synthetic feedback fault';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER test_refuse_feedback BEFORE INSERT ON ops.assistant_feedback
            FOR EACH ROW EXECUTE FUNCTION ops.test_refuse_feedback();
        """)
        try:
            with pytest.raises(psycopg.errors.RaiseException):
                decide(decision, store=store, actions=actions, erp_names=Erp())
            assert len(actions.accepted) == 1
            assert store.get(ident).status == "DISPATCH_PENDING"
            assert store.dispatch(ident).state == "SENDING"
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s", (ident,)
                ).fetchone()[0]
                == 0
            )
            assert (
                decide(
                    Decision(ident, "analyst.two", "reject", note="Reject"),
                    store=store,
                    actions=actions,
                    erp_names=Erp(),
                ).reason
                == "DISPATCH_RESERVED"
            )
        finally:
            conn.execute("DROP TRIGGER test_refuse_feedback ON ops.assistant_feedback")
        # Fault fixture only: simulate a process loss past its lease; no wall-clock shortcut in app.
        conn.execute(
            "UPDATE ops.assistant_dispatch SET lease_until=now()-interval '1 second' "
            "WHERE run_id=%s",
            (ident,),
        )
    assert decide(decision, store=store, actions=actions, erp_names=Erp({})).status == "APPROVED"
    assert actions.calls == 2 and len(actions.accepted) == 1
    assert store.dispatch(ident).attempt == 2
    with psycopg.connect(DSN) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s", (ident,)
            ).fetchone()[0]
            == 1
        )


def test_native_authoritative_refusal_is_distinct_from_rejected(native_store: PgRunStore) -> None:
    store = native_store
    ident = "race-refused"
    _seed(store, ident)

    class Refusal(FakeAdapter):
        def submit(self, action_type: str, body: dict[str, Any]) -> tuple[bool, str]:
            return False, "AUTHORITY_MISSING"

    actions = Refusal()
    outcome = decide(
        Decision(ident, "analyst.one", "approve"), store=store, actions=actions, erp_names=Erp()
    )
    assert outcome.status == "DISPATCH_REFUSED"
    assert store.dispatch(ident).state == "REFUSED"
    assert store.get(ident).status == "DISPATCH_REFUSED"
    assert (
        decide(
            Decision(ident, "analyst.two", "reject", note="Reject"),
            store=store,
            actions=actions,
            erp_names=Erp(),
        ).reason
        == "RUN_NOT_PENDING"
    )
    with psycopg.connect(DSN) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s", (ident,)
            ).fetchone()[0]
            == 0
        )


def test_native_wire_identity_with_actual_action_asgi_and_loopback(
    native_store: PgRunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Actual action ingress hashes raw bytes, real PostgreSQL stores the idempotency ledger.
    Service.request is replaced by a synthetic receipt recorder; no ERP or real operation.
    """
    from ct_actions import api, service
    from ct_actions.config import Settings
    from ct_actions.states import State

    assert DSN is not None
    store = native_store
    fake_calls: list[str] = []
    token = "synthetic-local-action-token"  # noqa: S105

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("CREATE TABLE ont.action(id text PRIMARY KEY)")
        # Actual webhook table DDL from 0013; unrelated anchor/catalogue setup is not needed.
        text = (ROOT / "infra/postgres/migrations/0013_actions_hardening.sql").read_text()
        start = text.index("CREATE TABLE IF NOT EXISTS ops.webhook_request")
        stop = text.index("DROP TRIGGER IF EXISTS webhook_request_append_only", start)
        conn.execute(text[start:stop])

    def fake_request(conn: Any, *args: Any, **kwargs: Any) -> Any:
        action_id = f"synthetic-action-{len(fake_calls) + 1}"
        fake_calls.append(action_id)
        conn.execute("INSERT INTO ont.action(id) VALUES (%s)", (action_id,))
        return service.Outcome(action_id, State.ACCEPTED, "allowed")

    monkeypatch.setattr(service, "request", fake_request)
    app = api.create_app(
        Settings(actions_token=token),
        conn_factory=lambda: psycopg.connect(DSN),
        erp=object(),
        registry={},
        org_id="org.test.synthetic",
    )
    # Only a local loopback ASGI server; no external network or genuine action service effect.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, lifespan="off", log_level="error", access_log=False
        )
    )
    thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        # Reproduce the historical raw-byte ID_REUSED on a genuine JSONB round trip.
        headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "ai-legacy-wire"}
        legacy = store.dispatch(LEGACY_RUN)
        assert legacy.intent.body == LEGACY_BODY
        with httpx.Client(base_url=base, trust_env=False) as client:
            first = client.post("/actions/OpenSupplierQuery", json=LEGACY_BODY, headers=headers)
            second = client.post(
                "/actions/OpenSupplierQuery", json=legacy.intent.body, headers=headers
            )
        assert first.status_code == 202
        assert second.status_code == 409 and second.json()["reason_code"] == "ID_REUSED"
        assert first.request.content != second.request.content
        assert len(fake_calls) == 1
        old = ActionsClient(base, token)
        refusal = decide(LEGACY_DECISION, store=store, actions=old, erp_names=Erp())
        assert refusal.reason == "DISPATCH_WIRE_UNVERIFIED" and refusal.status == "DISPATCH_PENDING"
        assert len(fake_calls) == 1

        ident = "canonical-wire"
        store.save(
            replace(
                _run(action="OpenSupplierQuery"), run_id=ident, exception_id=None, case_ref=ident
            )
        )
        decision = Decision(ident, "analyst.one", "approve")
        received: list[tuple[int, bytes]] = []

        class LostFirstAccepted(ActionsClient):
            def _post(self, path: str, body: Any) -> httpx.Response:
                reply = super()._post(path, body)
                received.append((reply.status_code, reply.request.content))
                if len(received) == 1:
                    raise ActionsUnavailable
                return reply

        actions = LostFirstAccepted(base, token)
        assert (
            decide(decision, store=store, actions=actions, erp_names=Erp()).status
            == "DISPATCH_PENDING"
        )
        reloaded = store.dispatch(ident)
        assert reloaded.intent.wire_sha256 == hashlib.sha256(received[0][1]).hexdigest()
        reply = decide(decision, store=store, actions=actions, erp_names=Erp())
        assert reply.status == "APPROVED"
        assert [status for status, _ in received] == [202, 200]
        assert received[0][1] == received[1][1]
        assert len(fake_calls) == 2  # one per distinct ID, not per HTTP POST
        with psycopg.connect(DSN) as conn:
            ledger = conn.execute(
                "SELECT body_sha256 FROM ops.webhook_request WHERE of_action_id=%s",
                (f"ai-{ident}",),
            ).fetchone()[0]
            assert ledger == reloaded.intent.wire_sha256
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.assistant_feedback WHERE run_id=%s", (ident,)
                ).fetchone()[0]
                == 1
            )
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()
