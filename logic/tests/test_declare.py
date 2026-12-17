"""Declare checks D1-D7 (Phase 4, task 4.10; PHASE_4_PLAN sections 3.11, 6.1). No database."""

# The fake connection stands in for a psycopg connection; only its call surface is used.
# mypy: disable-error-code="arg-type"

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from psycopg.types.json import Jsonb

from ct_logic import declare
from ct_logic.paths import read_sql
from ct_logic.types import RunContext

AS_OF = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
ACTIVITIES: dict[str, tuple[str, ...]] = {
    "po_create": ("Create PO", "Create Purchase Order Item"),
    "pr_create": ("Create Purchase Requisition Item",),
}
ROWS = [
    (
        "poi.bpi.R2-A",
        "D2",
        {"clear_event_id": "evt.bpi.R2-A.4", "clear_at": "2018-04-05T10:00:00Z"},
    ),
    ("poi.bpi.R7-D", "D6", {"pr_event_id": "evt.bpi.R7-D.1", "pr_at": "2018-08-04T10:00:00Z"}),
]


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeConn:
    """Records every statement. The SELECT of declare_checks.sql returns ROWS."""

    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.rows = ROWS if rows is None else rows
        self.statements: list[tuple[str, Any]] = []
        self.commits = 0

    def execute(self, sql: str, params: Any = None) -> FakeResult:
        self.statements.append((sql, params))
        if "ont.po_item" in sql:  # only declare_checks.sql reads the ontology
            return FakeResult(self.rows)
        return FakeResult([])

    def commit(self) -> None:
        self.commits += 1


def _ctx() -> RunContext:
    return RunContext(
        run_id="logic-20261214T090000Z",
        as_of=AS_OF,
        reference_time=AS_OF,
        tolerance_cents=100,
        dup_amount_rel=Decimal("0.005"),
        dup_window_days=30,
        dup_trigram_min=Decimal("0.8"),
        split_window_days=7,
        resolve_entities=True,
        activities=ACTIVITIES,
    )


# -- definitions ---------------------------------------------------------------------------------


def test_there_are_seven_checks_d1_to_d7() -> None:
    assert declare.CHECK_IDS == ("D1", "D2", "D3", "D4", "D5", "D6", "D7")


def test_the_activity_names_are_the_bpi_names_of_section_3_11() -> None:
    assert declare.GOODS_RECEIPT == "Record Goods Receipt"
    assert declare.CLEAR_INVOICE == "Clear Invoice"
    assert declare.RECORD_INVOICE_RECEIPT == "Record Invoice Receipt"
    assert declare.DELETE_PO_ITEM == "Delete Purchase Order Item"


def test_the_sql_names_every_check_and_restricts_to_bpi_items() -> None:
    sql = read_sql("declare_checks.sql")
    for check_id in declare.CHECK_IDS:
        assert f"'{check_id}'" in sql
    assert "_src_system = 'bpi'" in sql


def test_the_sql_takes_the_clock_and_the_names_as_parameters() -> None:
    sql = read_sql("declare_checks.sql")
    assert "%(as_of)s" in sql
    assert "%(act_po_create)s::text[]" in sql
    assert "%(act_pr_create)s::text[]" in sql
    for name in ("goods_receipt", "clear_invoice", "record_invoice", "delete_po_item"):
        assert f"%({name})s" in sql


def test_the_sql_is_strict_on_time_and_writes_nothing() -> None:
    sql = read_sql("declare_checks.sql")
    assert "occurred_at < c.occurred_at" in sql  # earlier is strict (L4)
    assert "occurred_at > d.del_at" in sql  # after is strict too
    for statement in (r"\bINSERT\s", r"\bDELETE\s+FROM\b", r"\bUPDATE\s", r"\bTRUNCATE\b"):
        assert re.search(statement, sql, flags=re.IGNORECASE) is None, statement


def test_the_sql_keeps_one_row_per_item_and_check() -> None:
    sql = read_sql("declare_checks.sql")
    assert sql.count("DISTINCT ON") >= 5  # every check that picks an event keeps one row


def test_the_sql_orders_its_output_by_item_then_check() -> None:
    assert 'ORDER BY v.item_id COLLATE "C", v.check_id COLLATE "C"' in read_sql(
        "declare_checks.sql"
    )


def test_params_hold_the_clock_the_role_arrays_and_the_names() -> None:
    params = declare.params(_ctx())
    assert params["as_of"] == AS_OF
    assert params["act_po_create"] == ["Create PO", "Create Purchase Order Item"]
    assert params["act_pr_create"] == ["Create Purchase Requisition Item"]
    assert params["clear_invoice"] == "Clear Invoice"
    assert params["delete_po_item"] == "Delete Purchase Order Item"


# -- run -----------------------------------------------------------------------------------------


def test_run_deletes_the_previous_rows_before_it_inserts() -> None:
    conn = FakeConn()
    declare.run(conn, _ctx())
    statements = [sql for sql, _ in conn.statements]
    delete_at = statements.index("DELETE FROM feat.conformance_violation")
    inserts = [
        i for i, sql in enumerate(statements) if "INSERT INTO feat.conformance_violation" in sql
    ]
    assert len(inserts) == len(ROWS)
    assert all(delete_at < index for index in inserts)


def test_run_writes_one_row_per_violation_with_the_clock_and_run_id() -> None:
    conn = FakeConn()
    declare.run(conn, _ctx())
    inserted = [params for sql, params in conn.statements if "INSERT INTO" in sql]
    item_id, check_id, as_of, run_id, evidence = inserted[0]
    assert (item_id, check_id) == ("poi.bpi.R2-A", "D2")
    assert as_of == AS_OF
    assert run_id == "logic-20261214T090000Z"
    assert isinstance(evidence, Jsonb)
    assert evidence.obj == ROWS[0][2]


def test_run_counts_every_check_including_the_zero_ones() -> None:
    counts = declare.run(FakeConn(), _ctx())
    assert counts == {"D1": 0, "D2": 1, "D3": 0, "D4": 0, "D5": 0, "D6": 1, "D7": 0}


def test_run_with_no_violation_still_clears_the_table() -> None:
    conn = FakeConn(rows=[])
    counts = declare.run(conn, _ctx())
    assert set(counts.values()) == {0}
    assert conn.statements[-1][0] == "DELETE FROM feat.conformance_violation"


def test_run_does_not_commit_the_callers_transaction() -> None:
    conn = FakeConn()
    declare.run(conn, _ctx())
    assert conn.commits == 0
