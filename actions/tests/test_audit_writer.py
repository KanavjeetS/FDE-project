"""The audit hash chain (PHASE_5_PLAN A2, A3): pure maths, plus the live single writer.

The pure tests build and verify chains in memory. The live tests append to the scratch database
and verify the chain it holds; they are skipped without CT_ACTIONS_SCRATCH=1 (see conftest.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from scratch import ENABLED, SKIP_REASON

from ct_actions.audit import chain_hash
from ct_actions.audit_writer import (
    audit_body,
    make_record,
    ont_hash_of,
    plain,
    strip_secrets,
    verify_rows,
)
from ct_actions.config import Settings
from ct_actions.db import connect_actions

T0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)


def chain(count: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev: str | None = None
    for index in range(count):
        record = make_record(
            prev_hash=prev,
            audit_id=f"aud.ct.t{index}",
            action_id="act.ct.t1",
            org_id="org.ct.test",
            created_at=T0 + timedelta(seconds=index),
            load_id="ct-actions",
            payload={"kind": "refusal", "index": index},
        )
        rows.append(record)
        prev = str(record["hash"])
    return rows


def test_plain_turns_money_times_and_floats_into_text() -> None:
    out = plain(
        {
            "total": Decimal("12.50"),
            "when": datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC),
            "count": 3,
            "ratio": 1.5,
            "lines": [Decimal("1")],
            "flag": True,
            "none": None,
        }
    )
    assert out == {
        "total": "12.50",
        "when": "2026-12-19T10:00:00Z",
        "count": 3,
        "ratio": "1.5",
        "lines": ["1"],
        "flag": True,
        "none": None,
    }


def test_plain_refuses_a_naive_time_a_non_string_key_and_an_unknown_type() -> None:
    with pytest.raises(ValueError, match="naive"):
        plain(datetime(2026, 12, 19, 10, 0, 0))
    with pytest.raises(TypeError):
        plain({1: "x"})
    with pytest.raises(TypeError):
        plain(object())


def test_strip_secrets_drops_credential_keys_at_any_depth() -> None:
    raw = {
        "hold_comment": "duplicate check",
        "Authorization": "token abc",
        "api_secret": "x",
        "auth": "y",
        "nested": {"password": "p", "token": "t", "keep": 1},
        "items": [{"secret_note": "s", "value": 2}],
    }
    assert strip_secrets(raw) == {
        "hold_comment": "duplicate check",
        "nested": {"keep": 1},
        "items": [{"value": 2}],
    }


def test_a_chain_verifies() -> None:
    assert verify_rows(chain(3)).ok
    assert verify_rows([]).ok


def test_the_first_row_has_no_previous_hash_and_each_row_links_to_the_one_before() -> None:
    rows = chain(3)
    assert rows[0]["hash_prev"] is None
    assert rows[1]["hash_prev"] == rows[0]["hash"]
    assert rows[2]["hash_prev"] == rows[1]["hash"]


def test_a_changed_payload_is_found_at_its_row() -> None:
    rows = chain(3)
    rows[1]["payload"] = {"kind": "tampered"}
    check = verify_rows(rows)
    assert not check.ok
    assert check.first_bad == 1


def test_a_broken_link_is_found() -> None:
    rows = chain(3)
    rows[2]["hash_prev"] = "0" * 64
    check = verify_rows(rows)
    assert not check.ok
    assert check.first_bad == 2


def test_a_changed_content_hash_is_found() -> None:
    rows = chain(2)
    rows[0]["_ont_hash"] = "1" * 64
    check = verify_rows(rows)
    assert not check.ok
    assert check.first_bad == 0


def test_the_record_hash_is_the_chain_hash_of_its_body_including_content_hash() -> None:
    row = make_record(
        prev_hash=None,
        audit_id="aud.ct.one",
        action_id="act.ct.one",
        org_id="org.ct.test",
        created_at=T0,
        load_id="ct-actions",
        payload={"b": 1, "a": "x"},
    )
    body = {key: value for key, value in row.items() if key != "hash"}
    assert row["hash"] == chain_hash(None, body)
    fields = {k: v for k, v in body.items() if k not in ("hash", "_ont_hash")}
    assert row["_ont_hash"] == ont_hash_of(fields)


def test_audit_body_carries_the_fixed_fields_and_no_secret() -> None:
    body = audit_body(
        kind="erpnext_write",
        action_type="hold_invoice",
        step="hold_invoice",
        target="PINV-1",
        on_behalf_of="ana.clerk",
        params={"hold_comment": "dup", "api_key": "k-1"},
        reason="dup",
        scenario_ts="2026-12-19",
        response_code=200,
        correlation_id="act.ct.x",
        ai_assisted=False,
        exception_id="exc.1",
        before={"on_hold": 0},
        after={"on_hold": 1},
    )
    assert body["request"] == {
        "target": "PINV-1",
        "on_behalf_of": "ana.clerk",
        "params": {"hold_comment": "dup"},
        "reason": "dup",
        "scenario_ts": "2026-12-19",
    }
    assert body["erpnext"] == {"before": {"on_hold": 0}, "after": {"on_hold": 1}}
    assert body["response_code"] == 200
    assert body["correlation_id"] == "act.ct.x"
    assert body["ai_assisted"] is False
    assert body["exception_id"] == "exc.1"
    assert "k-1" not in repr(body)


# Live: the single writer against the scratch database.


@pytest.fixture
def app_conn(live_settings: Settings) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    conn = connect_actions(replace(live_settings))
    try:
        yield conn
    finally:
        conn.close()


def insert_action(conn: psycopg.Connection[tuple[object, ...]], action_id: str) -> None:
    conn.execute(
        "INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,"
        " org_id, action_type, state, requester_id, approver_id, ai_assisted, target_key)"
        " VALUES (%s, 'ct', %s, 'ct-actions', now(), repeat('a', 64), 'org.ct.test',"
        " 'hold_invoice', 'REQUESTED', 'ana.clerk', NULL, false, 'PINV-AUDIT')",
        (action_id, action_id),
    )
    conn.commit()


@LIVE
def test_live_append_links_each_record_and_the_chain_verifies(
    app_conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    from ct_actions.audit_writer import append, verify_chain

    action_id = "act.ct.audit-live-1"
    insert_action(app_conn, action_id)
    first = append(app_conn, action_id, {"kind": "refusal", "decision": "role_missing"})
    second = append(app_conn, action_id, {"kind": "refusal", "decision": "ALREADY_HELD"})
    app_conn.commit()
    assert first.startswith("aud.ct.") and second.startswith("aud.ct.")
    assert first != second
    assert verify_chain(app_conn).ok


@LIVE
def test_live_append_refuses_an_unknown_action(
    app_conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    from ct_actions.audit_writer import append

    with pytest.raises(LookupError):
        append(app_conn, "act.ct.does-not-exist", {"kind": "refusal"})
    app_conn.rollback()
