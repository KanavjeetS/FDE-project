"""The audit chain check of the admin page: a copy of the hash logic of ct_actions.audit, checked
against the action service's own verifier so the two cannot drift apart."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from webapi_support import FakeConn

from ct_webapi import audit_chain
from ct_webapi.audit_chain import ChainCheck, canonical_json, chain_hash, ont_hash_of, verify_rows

T0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)


def _record(index: int, prev: str | None, *, payload: Any = None) -> dict[str, Any]:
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
        "payload": payload if payload is not None else {"amount": Decimal("12.5"), "n": index},
    }
    row["_ont_hash"] = ont_hash_of(row)
    row["hash"] = chain_hash(prev, {k: v for k, v in row.items() if k != "hash"})
    return row


def _chain(count: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev: str | None = None
    for index in range(count):
        row = _record(index, prev)
        rows.append(row)
        prev = str(row["hash"])
    return rows


def test_canonical_json_sorts_keys_and_writes_money_in_two_places() -> None:
    text = canonical_json({"b": Decimal("1.5"), "a": 2})
    assert text == '{"a":2,"b":"1.50"}'


def test_canonical_json_writes_utc_with_z_and_refuses_naive_times_and_floats() -> None:
    aware = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    assert canonical_json({"t": aware}) == '{"t":"2026-11-01T10:00:00Z"}'
    with pytest.raises(ValueError):
        canonical_json({"t": datetime(2026, 11, 1, 10, 0)})
    with pytest.raises(TypeError):
        canonical_json({"x": 1.5})


def test_the_first_hash_has_no_previous_part() -> None:
    body = {"a": 1}
    expected = hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
    assert chain_hash(None, body) == expected
    assert (
        chain_hash("abc", body)
        == hashlib.sha256(("abc" + canonical_json(body)).encode()).hexdigest()
    )


def test_an_untouched_chain_verifies() -> None:
    result = audit_chain.verify_rows(_chain(5))
    assert result == ChainCheck(ok=True, first_bad=None)


def test_an_empty_chain_verifies() -> None:
    assert audit_chain.verify_rows([]) == ChainCheck(ok=True, first_bad=None)


def test_a_changed_payload_is_found_at_its_row() -> None:
    rows = _chain(4)
    rows[2]["payload"] = {"amount": Decimal("999.00"), "n": 2}
    assert audit_chain.verify_rows(rows) == ChainCheck(ok=False, first_bad=2)


def test_a_broken_link_is_found_at_its_row() -> None:
    rows = _chain(4)
    rows[3]["hash_prev"] = "0" * 64
    assert audit_chain.verify_rows(rows) == ChainCheck(ok=False, first_bad=3)


def test_a_removed_middle_row_breaks_the_chain() -> None:
    rows = _chain(4)
    del rows[1]
    assert audit_chain.verify_rows(rows) == ChainCheck(ok=False, first_bad=1)


def test_a_content_hash_that_does_not_match_the_record_is_found() -> None:
    rows = _chain(3)
    rows[1]["_ont_hash"] = "f" * 64
    assert audit_chain.verify_rows(rows) == ChainCheck(ok=False, first_bad=1)


def test_a_row_without_its_hash_fields_does_not_verify() -> None:
    rows = _chain(2)
    del rows[1]["hash"]
    assert audit_chain.verify_rows(rows) == ChainCheck(ok=False, first_bad=1)


def test_the_logic_agrees_with_the_action_service_verifier() -> None:
    ct_writer = pytest.importorskip("ct_actions.audit_writer")
    good = _chain(6)
    assert verify_rows(good).ok == ct_writer.verify_rows(good).ok
    tampered = _chain(6)
    tampered[4]["payload"] = {"amount": Decimal("1.00"), "n": 4}
    ours = verify_rows(tampered)
    theirs = ct_writer.verify_rows(tampered)
    assert (ours.ok, ours.first_bad) == (theirs.ok, theirs.first_bad) == (False, 4)


def test_the_check_reads_the_whole_chain_in_order() -> None:
    rows = _chain(3)
    conn = FakeConn(
        {
            "FROM ont.audit_record a LEFT JOIN ops.audit_payload": [
                [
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
            ]
        }
    )
    assert audit_chain.check_chain(conn) == ChainCheck(ok=True, first_bad=None)
    assert any("ORDER BY a.created_at, a.id" in sql for sql, _ in conn.calls)
