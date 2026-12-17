"""Item facts and the input fingerprint (Phase 4, task 4.8). No database."""

# The fake connections stand in for psycopg connections; only their call surface is used.
# mypy: disable-error-code="arg-type"

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ct_logic import features
from ct_logic.canon import canonical, sha256_text
from ct_logic.paths import read_sql

ACTIVITIES: dict[str, tuple[str, ...]] = {
    "po_create": ("Create PO", "Create Purchase Order Item"),
    "approval": ("Change Approval for PO",),
    "price_change": ("Change Price",),
    "vendor_invoice": ("Vendor creates invoice",),
    "invoice": ("Receive Invoice", "Record Invoice Receipt"),
    "clear": ("Clear Invoice", "Remove Payment Block"),
    "pr_create": ("Create Purchase Requisition Item",),
    "debit_memo": ("Vendor creates debit memo",),
    "cancel": ("Cancel Invoice Receipt", "Delete Purchase Order Item"),
    "payment_block": ("Set Payment Block",),
}

DATA_END = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
FP = "ab" * 32


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]], rowcount: int = 0) -> None:
        self._rows = rows
        self.rowcount = rowcount

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeConn:
    """Answers each statement by the first key of `answers` that the SQL contains."""

    def __init__(self, answers: dict[str, FakeResult] | None = None) -> None:
        self.answers = answers or {}
        self.statements: list[str] = []
        self.commits = 0
        self.rollbacks = 0

    def execute(self, sql: str, params: Any = None) -> FakeResult:
        self.statements.append(sql)
        for key, result in self.answers.items():
            if key in sql:
                return result
        return FakeResult([], 0)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def ran(self, fragment: str) -> bool:
        return any(fragment in statement for statement in self.statements)


FINGERPRINT_ROWS = [("po_item", 3, 10), ("invoice", 2, 7), ("event_object", 9, 1234567)]


def _fingerprint_answer() -> FakeResult:
    return FakeResult([tuple(row) for row in FINGERPRINT_ROWS])


# -- parameters and SQL files --------------------------------------------------------------------


def test_activity_params_name_each_item_role_as_a_list() -> None:
    params = features.activity_params(ACTIVITIES)
    assert set(params) == {f"act_{role}" for role in features.ITEM_ROLES}
    assert params["act_clear"] == ["Clear Invoice", "Remove Payment Block"]


def test_activity_params_refuse_a_role_with_no_names() -> None:
    partial = {key: value for key, value in ACTIVITIES.items() if key != "clear"}
    with pytest.raises(ValueError, match="clear"):
        features.activity_params(partial)


def test_item_facts_sql_takes_only_the_role_arrays_and_no_clock() -> None:
    sql = read_sql("item_facts.sql")
    for role in features.ITEM_ROLES:
        assert f"%(act_{role})s::text[]" in sql
    assert "%(as_of)s" not in sql


def test_item_facts_sql_orders_its_events_by_time_then_id() -> None:
    sql = read_sql("item_facts.sql")
    assert "ORDER BY item_id, occurred_at, event_id" in sql


def test_fingerprint_sql_covers_the_object_tables_and_the_event_links() -> None:
    sql = read_sql("fingerprint.sql")
    for table in ("ont.po_item", "ont.invoice", "ont.process_event", "ont.event_object"):
        assert table in sql
    # Supplier and exception rows are written by the logic layer itself (risk, engine).
    assert "FROM ont.supplier" not in sql
    assert "FROM ont.exception" not in sql


# -- fingerprint --------------------------------------------------------------------------------


def test_fingerprint_is_the_sha256_of_the_canonical_counts_and_sums() -> None:
    expected = sha256_text(
        canonical({"po_item": [3, 10], "invoice": [2, 7], "event_object": [9, 1234567]})
    )
    assert features.fingerprint_from_rows(FINGERPRINT_ROWS) == expected


def test_fingerprint_does_not_depend_on_row_order() -> None:
    reversed_rows = list(reversed(FINGERPRINT_ROWS))
    assert features.fingerprint_from_rows(reversed_rows) == features.fingerprint_from_rows(
        FINGERPRINT_ROWS
    )


def test_fingerprint_changes_when_one_sum_changes() -> None:
    changed = [("po_item", 3, 11), *FINGERPRINT_ROWS[1:]]
    assert features.fingerprint_from_rows(changed) != features.fingerprint_from_rows(
        FINGERPRINT_ROWS
    )


def test_fingerprint_refuses_a_table_listed_twice() -> None:
    with pytest.raises(ValueError, match="po_item"):
        features.fingerprint_from_rows([("po_item", 1, 1), ("po_item", 2, 2)])


def test_fingerprint_reads_the_sql_and_hashes_the_rows() -> None:
    conn = FakeConn({"ont.event_object": _fingerprint_answer()})
    assert features.fingerprint(conn) == features.fingerprint_from_rows(FINGERPRINT_ROWS)
    assert conn.ran("ont.po_item")


# -- ensure_item_facts (no database) ------------------------------------------------------------


def _build_row(fp: str) -> FakeResult:
    return FakeResult([(fp, DATA_END)])


def _rebuild_answers(fp: str | None) -> dict[str, FakeResult]:
    answers: dict[str, FakeResult] = {
        "ont.event_object": _fingerprint_answer(),
        "FROM feat.build WHERE name": (_build_row(fp) if fp is not None else FakeResult([])),
        "INSERT INTO feat.item_facts": FakeResult([], 3),
        "max(occurred_at)": FakeResult([(DATA_END,)]),
        "SELECT count(*) FROM feat.item_facts": FakeResult([(3,)]),
    }
    return answers


def test_ensure_skips_the_rebuild_when_the_fingerprint_matches() -> None:
    conn = FakeConn(_rebuild_answers(features.fingerprint_from_rows(FINGERPRINT_ROWS)))
    rebuilt, data_end = features.ensure_item_facts(conn, ACTIVITIES)
    assert (rebuilt, data_end) == (False, DATA_END)
    assert not conn.ran("TRUNCATE feat.item_facts")
    assert conn.commits == 0


def test_ensure_rebuilds_when_the_fingerprint_differs() -> None:
    conn = FakeConn(_rebuild_answers("cd" * 32))
    rebuilt, data_end = features.ensure_item_facts(conn, ACTIVITIES)
    assert (rebuilt, data_end) == (True, DATA_END)
    assert conn.ran("TRUNCATE feat.item_facts")
    assert conn.ran("INSERT INTO feat.build")
    assert conn.commits == 1


def test_ensure_rebuilds_when_no_build_row_exists() -> None:
    conn = FakeConn(_rebuild_answers(None))
    assert features.ensure_item_facts(conn, ACTIVITIES) == (True, DATA_END)


def test_ensure_rebuilds_when_forced_even_with_a_matching_fingerprint() -> None:
    conn = FakeConn(_rebuild_answers(features.fingerprint_from_rows(FINGERPRINT_ROWS)))
    assert features.ensure_item_facts(conn, ACTIVITIES, force=True) == (True, DATA_END)


def test_ensure_refuses_a_build_with_no_ok_event() -> None:
    answers = _rebuild_answers(None)
    answers["max(occurred_at)"] = FakeResult([(None,)])
    conn = FakeConn(answers)
    with pytest.raises(RuntimeError, match="no OK event"):
        features.ensure_item_facts(conn, ACTIVITIES)
    assert conn.commits == 0
    assert conn.rollbacks == 1


# -- classes ------------------------------------------------------------------------------------


def test_classes_maps_table_and_column_to_the_provenance_class() -> None:
    conn = FakeConn(
        {
            "FROM ont.property": FakeResult(
                [
                    ("employee", "approval_limit_eur", "synthetic"),
                    ("invoice", "amount_eur", "observed"),
                ]
            )
        }
    )
    assert features.classes(conn) == {
        ("employee", "approval_limit_eur"): "synthetic",
        ("invoice", "amount_eur"): "observed",
    }
