"""Admin reads (PHASE_6_PLAN task 6.5): clock and the last 20 logic runs, rule versions, and the
audit list with its chain check. AP_MANAGER only; the chain check is cached for 30 seconds."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app
from ct_webapi.audit_chain import chain_hash, ont_hash_of

T0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
CLOCK = "FROM ops.clock WHERE id = 'main'"
RUNS = "FROM ops.logic_run ORDER BY started_at DESC LIMIT 20"
PAGE = "ORDER BY a.created_at DESC, a.id DESC"
CHAIN = "ORDER BY a.created_at, a.id"


def _audit_row(index: int, prev: str | None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": f"aud.{index:04d}",
        "_src_system": "ct_actions",
        "_src_record_id": f"act.{index}",
        "_load_id": "load-1",
        "_loaded_at": T0,
        "org_id": "org.ct.fixture",
        "hash_prev": prev,
        "created_at": T0,
        "action_key": "HoldInvoice",
        "payload": {"amount": Decimal("12.5"), "n": index},
    }
    row["_ont_hash"] = ont_hash_of(row)
    row["hash"] = chain_hash(prev, {k: v for k, v in row.items() if k != "hash"})
    return row


def _chain_rows(count: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev: str | None = None
    for index in range(count):
        row = _audit_row(index, prev)
        rows.append(row)
        prev = str(row["hash"])
    return rows


def _chain_tuples(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (
            r["id"],
            r["_src_system"],
            r["_src_record_id"],
            r["_load_id"],
            r["_loaded_at"],
            r["_ont_hash"],
            r["org_id"],
            r["hash_prev"],
            r["hash"],
            r["created_at"],
            r["action_key"],
            r["payload"],
        )
        for r in rows
    ]


def _page_tuples(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (
            r["id"],
            r["created_at"],
            r["action_key"],
            r["org_id"],
            r["hash_prev"],
            r["hash"],
            r["payload"],
        )
        for r in reversed(rows)
    ]


def _client(manager: bool = True, **answers: Any) -> tuple[TestClient, FakeConn]:
    rows = _chain_rows(3)
    base: dict[str, Any] = {
        CLOCK: [[(datetime(2026, 12, 1, tzinfo=UTC), "FROZEN", None, "logic-x", T0)]],
        RUNS: [
            [
                (
                    "logic-x",
                    T0,
                    "dbt",
                    {"R1": "R1-1+dd07cab6"},
                    "ok",
                    {"exceptions": 10},
                    T0,
                    T0,
                    "fp-abc",
                ),
            ]
        ],
        PAGE: [_page_tuples(rows)],
        CHAIN: [_chain_tuples(rows)],
    }
    # overrides first: the fake answers the first marker found in the SQL, in dict order
    merged: dict[str, Any] = dict(answers)
    for key, value in base.items():
        merged.setdefault(key, value)
    conn = FakeConn(merged)
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    if manager:
        login(client, settings)
    else:
        login(client, settings, user_code="ana.clerk", roles=("AP_CLERK",))
    return client, conn


def test_the_admin_reads_need_a_session() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    assert client.get("/api/admin/clock").status_code == 401
    assert client.get("/api/admin/rules").status_code == 401
    assert client.get("/api/admin/audit").status_code == 401


def test_a_clerk_is_refused_every_admin_read() -> None:
    client, _ = _client(manager=False)
    for path in ("/api/admin/clock", "/api/admin/rules", "/api/admin/audit"):
        response = client.get(path)
        assert response.status_code == 403
        assert response.json() == {"reason_code": "FORBIDDEN"}


def test_the_clock_page_has_the_clock_and_the_last_runs() -> None:
    client, _ = _client()
    body = client.get("/api/admin/clock").json()
    assert body["clock"] == {
        "as_of": "2026-12-01T00:00:00Z",
        "mode": "FROZEN",
        "step_seconds": None,
        "updated_run_id": "logic-x",
        "updated_at": "2026-11-01T09:00:00Z",
    }
    assert body["runs"] == [
        {
            "run_id": "logic-x",
            "as_of": "2026-11-01T09:00:00Z",
            "engine": "dbt",
            "status": "ok",
            "counts": {"exceptions": 10},
            "started_at": "2026-11-01T09:00:00Z",
            "finished_at": "2026-11-01T09:00:00Z",
            "data_fingerprint": "fp-abc",
        }
    ]


def test_a_missing_clock_row_is_an_empty_clock() -> None:
    client, _ = _client(**{CLOCK: [[]]})
    assert client.get("/api/admin/clock").json()["clock"] is None


def test_the_rules_are_the_latest_run_and_its_history() -> None:
    client, _ = _client()
    body = client.get("/api/admin/rules").json()
    assert body["rules"] == [
        {"rule_id": "R1", "version": "R1-1+dd07cab6", "last_run_id": "logic-x"}
    ]


def test_the_audit_list_is_newest_first_with_the_chain_status() -> None:
    client, _ = _client()
    body = client.get("/api/admin/audit").json()
    assert body["chain_ok"] is True
    assert body["first_bad"] is None
    assert [r["id"] for r in body["rows"]] == ["aud.0002", "aud.0001", "aud.0000"]
    first = body["rows"][0]
    assert set(first) == {
        "id",
        "created_at",
        "action_key",
        "org_id",
        "hash_prev",
        "hash",
        "payload",
    }
    assert first["payload"]["n"] == 2
    assert body["next_cursor"] is None


def test_a_broken_chain_is_reported_with_its_first_bad_row() -> None:
    rows = _chain_rows(3)
    rows[1]["payload"] = {"amount": Decimal("99.00"), "n": 1}
    client, _ = _client(**{CHAIN: [_chain_tuples(rows)]})
    body = client.get("/api/admin/audit").json()
    assert body["chain_ok"] is False
    assert body["first_bad"] == 1


def test_a_full_page_gives_a_cursor_that_reads_the_next_page() -> None:
    rows = _chain_rows(3)
    client, _conn = _client(**{PAGE: [_page_tuples(rows)[:2]]})
    body = client.get("/api/admin/audit?limit=2").json()
    assert len(body["rows"]) == 2
    assert body["next_cursor"] is not None
    decoded = json.loads(base64.urlsafe_b64decode(body["next_cursor"] + "=="))
    assert decoded["i"] == "aud.0001"


def test_the_next_page_uses_the_keyset_on_created_at_and_id() -> None:
    rows = _chain_rows(3)
    cursor = (
        base64.urlsafe_b64encode(
            json.dumps({"t": "2026-11-01T09:00:00Z", "i": "aud.0001"}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    client, conn = _client(
        **{
            "(a.created_at, a.id) < (%(t)s, %(i)s)": [_page_tuples(rows)[2:]],
            PAGE: [_page_tuples(rows)],
        }
    )
    body = client.get(f"/api/admin/audit?cursor={cursor}")
    assert body.status_code == 200
    assert [r["id"] for r in body.json()["rows"]] == ["aud.0000"]
    _sql, params = next(c for c in conn.calls if "(a.created_at, a.id) <" in c[0])
    assert params["i"] == "aud.0001"


def test_a_bad_cursor_is_refused() -> None:
    client, _ = _client()
    response = client.get("/api/admin/audit?cursor=%%%")
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_CURSOR"}


def test_the_limit_is_bounded() -> None:
    client, _ = _client()
    assert client.get("/api/admin/audit?limit=0").status_code == 422
    assert client.get("/api/admin/audit?limit=201").status_code == 422


def test_the_chain_check_is_cached_for_thirty_seconds() -> None:
    client, conn = _client()
    client.get("/api/admin/audit")
    client.get("/api/admin/audit")
    chain_reads = [c for c in conn.calls if CHAIN in c[0]]
    assert len(chain_reads) == 1
