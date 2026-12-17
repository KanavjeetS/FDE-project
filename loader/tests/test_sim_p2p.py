"""The simulated P2P log, pure checks (Phase 3, task 3.5). Reads the hand-written fixture only.

The derivations (keys, the payment rule, the supplier rule, DQ1, the exercise answers) run in SQL
and are checked against the database in tests/smoke/test_sim_p2p_live.py, on the same fixture.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ct_loader.sim_p2p import (
    HOLD_TOLERANCE_EUR,
    SIM_SQL,
    TABLE_ORDER,
    SimEvent,
    SimLog,
    SimObject,
    is_hold,
    load_day,
    parse,
    row_hash,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sim_mini.xml"


@pytest.fixture(scope="module")
def log() -> SimLog:
    return parse(FIXTURE)


def _object(log: SimLog, object_id: str) -> SimObject:
    found = [o for o in log.objects if o.object_id == object_id]
    assert len(found) == 1
    return found[0]


def _event(log: SimLog, event_id: str) -> SimEvent:
    found = [e for e in log.events if e.event_id == event_id]
    assert len(found) == 1
    return found[0]


def test_parse_counts(log: SimLog) -> None:
    assert len(log.objects) == 16
    assert len(log.events) == 24
    assert len(log.e2o) == 47
    users = {e.user_code for e in log.events if e.user_code}
    assert len(users) == 8


def test_object_types_are_counted(log: SimLog) -> None:
    counts = Counter(o.object_type for o in log.objects)
    assert counts == {
        "Purchase Requisition": 2,
        "Purchase Order": 3,
        "Goods Receipt": 3,
        "Invoice": 3,
        "Payment": 3,
        "Supplier": 2,
    }


def test_attrs_kept_verbatim_and_time_attribute_ignored(log: SimLog) -> None:
    po1 = _object(log, "PO1")
    assert po1.attrs == {
        "order_date": "2024-09-02 09:00:00.000000",
        "total_amount": "1000.00",
        "status": "Created",
    }


def test_event_number_time_and_attributes(log: SimLog) -> None:
    e24 = _event(log, "E24")
    assert e24.event_no == 24
    assert e24.event_type == "Make Payment"
    assert e24.occurred_at == datetime(2024, 9, 9, 10, 0, tzinfo=UTC)
    assert e24.user_code == "AP3"
    assert e24.cost_center is None
    assert e24.location is None
    e13 = _event(log, "E13")
    assert e13.location == "Warehouse B"
    assert e13.attrs == {"user": "Warehouse1", "location": "Warehouse B"}


def test_naive_event_time_is_utc(log: SimLog) -> None:
    for event in log.events:
        assert event.occurred_at.tzinfo is UTC


def test_relationship_ordinal_is_the_position_in_objects(log: SimLog) -> None:
    rows = [(r.object_id, r.ordinal, r.qualifier) for r in log.e2o if r.event_id == "E4"]
    assert rows == [("PR1", 1, "None"), ("PO1", 2, "None")]


def test_every_relationship_points_at_a_parsed_object(log: SimLog) -> None:
    ids = {o.object_id for o in log.objects}
    assert {r.object_id for r in log.e2o} <= ids


def test_hold_tolerance_is_a_named_one_euro_setting() -> None:
    assert Decimal("1") == HOLD_TOLERANCE_EUR


@pytest.mark.parametrize(
    ("invoiced", "ordered", "held"),
    [
        (Decimal("1000.00"), Decimal("1000.00"), False),
        (Decimal("1001.00"), Decimal("1000.00"), False),  # difference 1.00 is still OK
        (Decimal("1001.01"), Decimal("1000.00"), True),  # difference 1.01 is HOLD
        (Decimal("998.99"), Decimal("1000.00"), True),
        (Decimal("0"), Decimal("0.01"), False),
    ],
)
def test_hold_rule_tolerance_1(invoiced: Decimal, ordered: Decimal, held: bool) -> None:
    assert is_hold(invoiced, ordered) is held


def test_load_day_is_utc_midnight_of_the_given_instant() -> None:
    assert load_day(datetime(2026, 12, 13, 15, 30, tzinfo=UTC)) == datetime(
        2026, 12, 13, tzinfo=UTC
    )


def test_row_hash_is_stable_and_sensitive_to_source_values() -> None:
    base = {"event_id": "E1", "attrs": {"user": "User1"}}
    assert row_hash(base) == row_hash({"attrs": {"user": "User1"}, "event_id": "E1"})
    assert row_hash(base) != row_hash({"event_id": "E1", "attrs": {"user": "User2"}})
    assert len(row_hash(base)) == 64


def test_table_order_and_sql_keys() -> None:
    assert TABLE_ORDER == (
        "organization",
        "supplier",
        "employee",
        "purchase_order",
        "po_item",
        "purchase_requisition",
        "goods_receipt",
        "invoice",
        "payment",
        "process_event",
        "event_object",
        "exception",
    )
    # event_object and exception are written by their own statements (ON CONFLICT DO NOTHING)
    assert set(SIM_SQL) == set(TABLE_ORDER) - {"organization", "event_object", "exception"}
