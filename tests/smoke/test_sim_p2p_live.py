"""Live checks of the simulated P2P log (Phase 3, task 3.5; gate G3.7).

Two kinds of test:
- Fixture tests (loader/tests/fixtures/sim_mini.xml) run in a transaction that is always
  rolled back. The owner login first clears the sim rows (stg.sim_*, the ont rows with
  _src_system 'sim', and the DQ1 exceptions); then ct_loader stages and builds the fixture.
  Nothing is committed.
- Full-file tests (CT_SIM_FULL=1) read what `python -m ct_loader.sim_p2p` committed from
  data/raw/ocel_sim/02_p2p.xml. They are the G3.7 numbers. The second-run test runs main() again.

Needs `make db-migrate` and the file landed (`python -m ct_loader.land`).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from ct_dataplane.db import connect
from ct_loader import dq_bpi, sim_p2p
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import is_noop

Conn = psycopg.Connection[tuple[object, ...]]
FULL = os.environ.get("CT_SIM_FULL") == "1"
full_only = pytest.mark.skipif(
    not FULL, reason="gate G3.7: set CT_SIM_FULL=1 after the full simulated log is loaded"
)
LOAD_DAY = datetime(2026, 12, 13, tzinfo=UTC)

CLEAR_SIM = (
    "DELETE FROM ont.event_object WHERE _src_system = 'sim'",
    "DELETE FROM ont.exception WHERE _src_system = 'sim' OR _src_record_id LIKE 'DQ1.%'",
    "DELETE FROM ont.process_event WHERE _src_system = 'sim'",
    "DELETE FROM ont.payment WHERE _src_system = 'sim'",
    "DELETE FROM ont.invoice WHERE _src_system = 'sim'",
    "DELETE FROM ont.goods_receipt WHERE _src_system = 'sim'",
    "DELETE FROM ont.purchase_requisition WHERE _src_system = 'sim'",
    "DELETE FROM ont.po_item WHERE _src_system = 'sim'",
    "DELETE FROM ont.purchase_order WHERE _src_system = 'sim'",
    "DELETE FROM ont.supplier WHERE _src_system = 'sim'",
    "DELETE FROM ont.employee WHERE _src_system = 'sim'",
    "DELETE FROM stg.sim_e2o",
    "DELETE FROM stg.sim_event",
    "DELETE FROM stg.sim_object",
)


def _rows(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(row) for row in cursor.fetchall()]


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    rows = _rows(conn, sql, params)
    assert len(rows) == 1
    return rows[0][0]


@pytest.fixture
def isolated(settings: dict[str, str], repo_root: Path) -> Iterator[Conn]:
    """The fixture staged and built as ct_loader, inside a transaction that is rolled back."""
    owner = connect(settings)
    try:
        owner.execute("SET TIME ZONE 'UTC'")
        for statement in CLEAR_SIM:
            owner.execute(statement)
        owner.execute("SET ROLE ct_loader")
        now = datetime.now(UTC)
        load_id = new_load_id("sim_p2p", now)
        log = sim_p2p.parse(repo_root / "loader" / "tests" / "fixtures" / "sim_mini.xml")
        sim_p2p.stage(owner, log, load_id=load_id, loaded_at=now)
        dq_bpi.apply(owner, table="sim_event", future_after=LOAD_DAY)
        sim_p2p.build(owner, load_id=load_id, loaded_at=now)
        yield owner
    finally:
        owner.rollback()
        owner.close()


@pytest.fixture
def reader(settings: dict[str, str]) -> Iterator[Conn]:
    """ct_loader on the committed data (read only; rolled back at the end)."""
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


# ─── fixture tests (rolled back) ─────────────────────────────────────────────────────────────


def test_fixture_counts(isolated: Conn) -> None:
    assert _rows(isolated, "SELECT count(*) FROM stg.sim_object") == [(16,)]
    assert _rows(isolated, "SELECT count(*) FROM stg.sim_event") == [(24,)]
    assert _rows(isolated, "SELECT count(*) FROM stg.sim_e2o") == [(47,)]
    expected = {
        "supplier": 2,
        "employee": 8,
        "purchase_requisition": 2,
        "purchase_order": 3,
        "po_item": 3,
        "goods_receipt": 3,
        "invoice": 4,
        "payment": 3,
        "process_event": 24,
        "event_object": 65,
    }
    for table, count in expected.items():
        found = _one(
            isolated,
            f"SELECT count(*) FROM ont.{table} WHERE _src_system = 'sim'",  # noqa: S608
        )
        assert found == count, table


def test_every_fixture_event_has_an_event_object_row(isolated: Conn) -> None:
    assert (
        _one(
            isolated,
            "SELECT count(*) FROM ont.process_event AS pe "
            "WHERE pe._src_system = 'sim' AND NOT EXISTS "
            "(SELECT 1 FROM ont.event_object AS eo WHERE eo.event_id = pe.id)",
        )
        == 0
    )


def test_payment_resolves_to_latest_receive_invoice(isolated: Conn) -> None:
    rows = dict(
        _rows(
            isolated,
            "SELECT id, invoice_id FROM ont.payment WHERE _src_system = 'sim'",
        )
    )
    assert rows["pay.sim.Payment1.Invoice1.PO3"] == "inv.sim.Invoice1.PO3"
    assert rows["pay.sim.Payment3.Invoice4.PO1"] == "inv.sim.Invoice4.PO1"
    assert "pay.sim.Payment1.Invoice1.PO1" not in rows


def test_po_supplier_is_earliest_send(isolated: Conn) -> None:
    rows = dict(
        _rows(isolated, "SELECT id, supplier_id FROM ont.purchase_order WHERE _src_system = 'sim'")
    )
    assert rows["po.sim.PO2"] == "sup.sim.Supplier1"
    assert rows["po.sim.PO3"] == "sup.sim.Supplier2"


def test_invoice_keys_per_order(isolated: Conn) -> None:
    keys = {
        row[0] for row in _rows(isolated, "SELECT id FROM ont.invoice WHERE _src_system = 'sim'")
    }
    assert keys == {
        "inv.sim.Invoice1.PO1",
        "inv.sim.Invoice4.PO1",
        "inv.sim.Invoice2.PO2",
        "inv.sim.Invoice1.PO3",
    }


def test_one_item_per_order(isolated: Conn) -> None:
    assert (
        _rows(
            isolated,
            "SELECT purchase_order_id, count(*) FROM ont.po_item WHERE _src_system = 'sim' "
            "GROUP BY purchase_order_id HAVING count(*) <> 1",
        )
        == []
    )
    assert _one(isolated, "SELECT count(*) FROM ont.po_item WHERE _src_system = 'sim'") == 3


def test_dq1_rows_for_reused_ids_only(isolated: Conn) -> None:
    rows = _rows(
        isolated,
        "SELECT rule_id, subject_key, invoice_id, severity, status, _src_system "
        "FROM ont.exception WHERE rule_id = 'DQ1' ORDER BY subject_key",
    )
    assert rows == [
        ("DQ1", "inv.sim.Invoice1.PO1", "inv.sim.Invoice1.PO1", "MEDIUM", "OPEN", "ct"),
        ("DQ1", "inv.sim.Invoice1.PO3", "inv.sim.Invoice1.PO3", "MEDIUM", "OPEN", "ct"),
    ]


def test_event_object_po_gives_order_and_item(isolated: Conn) -> None:
    rows = set(
        _rows(
            isolated,
            "SELECT object_key, qualifier FROM ont.event_object WHERE event_id = 'evt.sim.E4'",
        )
    )
    assert rows == {
        ("pr.sim.PR1", "requisition"),
        ("po.sim.PO1", "order"),
        ("poi.sim.PO1", "item"),
    }


def test_fixture_ties_are_flagged_and_nothing_else(isolated: Conn) -> None:
    summary = dq_bpi.summary(isolated, "sim_event")
    assert summary == {"OK": 22, "PRE_2018": 0, "FUTURE": 0, "TIED": 2, "tie_groups": 1}


def test_fixture_exercise_answers(isolated: Conn) -> None:
    found = sim_p2p.answers(isolated)
    assert found.orders == 3
    assert found.ok == 2
    assert found.hold == 1
    assert found.mismatch_events == 1
    assert found.mismatch_orders == 1
    assert found.mismatch_and_held == 1
    assert found.held_two_invoices == 0
    assert found.reused_invoice_numbers == 1
    assert found.held_touching_reused == 1
    assert found.held_with_neither == 0
    assert found.held_paid == 1
    assert found.payment_links == 3
    assert found.late_payments == 0
    # due at 00:00, paid at 10:00 the day before: 23d14h and 26d14h, floor to whole days
    assert (found.min_days_early, found.max_days_early) == (23, 26)
    assert found.rating == {"A": (0, 2), "B": (1, 2)}
    assert found.dq1_rows == 2
    assert found.dq1_invoice_numbers == 1


def test_second_run_on_the_fixture_changes_nothing(isolated: Conn, repo_root: Path) -> None:
    now = datetime.now(UTC)
    load_id = new_load_id("sim_p2p", now)
    log = sim_p2p.parse(repo_root / "loader" / "tests" / "fixtures" / "sim_mini.xml")
    counts = dict(sim_p2p.stage(isolated, log, load_id=load_id, loaded_at=now))
    flags = dq_bpi.apply(isolated, table="sim_event", future_after=LOAD_DAY)
    counts["dq_bpi.sim_event"] = flags
    counts.update(sim_p2p.build(isolated, load_id=load_id, loaded_at=now))
    assert is_noop(counts)


# ─── full file (CT_SIM_FULL=1): the G3.7 numbers ───────────────────────────────────────────


@full_only
def test_gate3_g37_loaded(reader: Conn) -> None:
    assert _rows(reader, "SELECT count(*) FROM stg.sim_object") == [(4493,)]
    assert _rows(reader, "SELECT count(*) FROM stg.sim_event") == [(8300,)]
    assert _rows(reader, "SELECT count(*) FROM stg.sim_e2o") == [(16827,)]
    expected = {
        "supplier": 50,
        "employee": 75,
        "purchase_requisition": 1000,
        "purchase_order": 870,
        "po_item": 870,
        "goods_receipt": 900,
        "invoice": 900,
        "payment": 900,
        "process_event": 8300,
    }
    for table, count in expected.items():
        assert (
            _one(
                reader,
                f"SELECT count(*) FROM ont.{table} WHERE _src_system = 'sim'",  # noqa: S608
            )
            == count
        ), table
    assert (
        _one(
            reader,
            "SELECT count(*) FROM ont.process_event AS pe "
            "WHERE pe._src_system = 'sim' AND NOT EXISTS "
            "(SELECT 1 FROM ont.event_object AS eo WHERE eo.event_id = pe.id)",
        )
        == 0
    )


@full_only
def test_gate3_g37_hold(reader: Conn) -> None:
    found = sim_p2p.answers(reader)
    assert (found.orders, found.ok, found.hold) == (870, 803, 67)
    assert found.po3411_ok is True
    assert found.po3411_supplier == "sup.sim.Supplier14"


@full_only
def test_gate3_g37_exercise1(reader: Conn) -> None:
    found = sim_p2p.answers(reader)
    assert (found.mismatch_events, found.mismatch_orders) == (77, 77)
    assert found.mismatch_and_held == 8
    assert found.held_two_invoices == 30
    assert found.reused_invoice_numbers == 41
    assert found.held_touching_reused == 44
    assert found.held_with_neither == 0
    assert found.held_paid == 67


@full_only
def test_gate3_g37_exercise2(reader: Conn) -> None:
    found = sim_p2p.answers(reader)
    assert found.payment_links == 900
    assert found.late_payments == 0
    # the ontology document's figures: 16 to 33 whole days early (floor of the time difference)
    assert (found.min_days_early, found.max_days_early) == (16, 33)


@full_only
def test_gate3_g37_exercise4(reader: Conn) -> None:
    assert sim_p2p.answers(reader).rating == {"A": (20, 223), "B": (43, 388), "C": (34, 289)}


@full_only
def test_gate3_g37_dq1(reader: Conn) -> None:
    found = sim_p2p.answers(reader)
    assert found.dq1_rows == 83
    assert found.dq1_invoice_numbers == 41
    assert (
        _one(
            reader,
            "SELECT count(*) FROM ont.exception WHERE rule_id = 'DQ1' AND invoice_id IS NULL",
        )
        == 0
    )


@full_only
def test_rerun_is_noop(reader: Conn) -> None:
    reader.rollback()
    assert sim_p2p.main([]) == 0
    rows = _rows(
        reader,
        "SELECT counts FROM ops.load_run WHERE step = 'sim_p2p' AND status = 'ok' "
        "ORDER BY started_at DESC LIMIT 1",
    )
    assert rows, "no finished sim_p2p run"
    for table, count in rows[0][0].items():  # type: ignore[union-attr]
        assert count["inserted"] == 0, table
        assert count["updated"] == 0, table
