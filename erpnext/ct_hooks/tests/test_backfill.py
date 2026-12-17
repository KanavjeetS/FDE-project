"""Host tests for the creation and owner back-fill (task 3.19, spec section 8.2, backfill.py).

The statements run against a fake database that keeps the mismatch count of each table, so the
rule "a second run changes 0 rows" is tested without ERPNext. The live check is in
tests/smoke/test_projection_live.py.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection import backfill  # noqa: E402
from ct_hooks.projection.backfill import (  # noqa: E402
    BackfillError,
    FrappeDb,
    execute,
    plan_rows,
)

FIXTURE = CT_HOOKS_ROOT / "tests" / "fixtures" / "input_min.jsonl"
LOAD_ID = "fixture-min"

MAPPING = [
    ("po.0001", "Purchase Order", "PO-0001"),
    ("po.0002", "Purchase Order", "PO-0002"),
    ("gr.0001", "Purchase Receipt", "PR-0001"),
    ("inv.0001", "Purchase Invoice", "PI-0001"),
    ("gr.0002", "Purchase Receipt", "PR-0002"),
    ("inv.0002", "Purchase Invoice", "PI-0002"),
    ("inv.0003", "Purchase Invoice", "PI-0003"),
    ("pay.0001", "Payment Entry", "PE-0001"),
]


def _write_mapping(out: Path, lines: list[dict[str, str]]) -> None:
    folder = out / LOAD_ID
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(line, sort_keys=True) + "\n" for line in lines)
    (folder / "mapping.jsonl").write_text(text, encoding="utf-8")


def _mapping_lines(entries: list[tuple[str, str, str]] = MAPPING) -> list[dict[str, str]]:
    return [{"key": key, "doctype": doctype, "name": name} for key, doctype, name in entries]


@pytest.fixture
def out(tmp_path: Path) -> Path:
    _write_mapping(tmp_path, _mapping_lines())
    return tmp_path


class FakeDb:
    """Keeps the number of rows each table would change; an UPDATE sets it to zero."""

    def __init__(self, mismatch: dict[str, int]) -> None:
        self.mismatch = dict(mismatch)
        self.statements: list[str] = []
        self.inserted: list[tuple[Any, ...]] = []
        self.comments: list[str] = []
        self.commits = 0

    def sql(self, query: str, values: Any = ()) -> list[tuple[Any, ...]]:
        self.statements.append(query)
        if query.startswith("INSERT INTO ct_backfill"):
            self.inserted.append(tuple(values))
            return []
        if query.startswith("SELECT COUNT(*)"):
            return [(self.mismatch.get(_table(query), 0),)]
        if query.startswith("UPDATE"):
            self.mismatch[_table(query)] = 0
        return []

    def comment_company(self, content: str) -> None:
        self.comments.append(content)

    def commit(self) -> None:
        self.commits += 1


def _table(query: str) -> str:
    match = re.search(r"`(tab[^`]+)`", query)
    assert match is not None, query
    return match.group(1)


BEFORE = {
    "tabPurchase Order": 2,
    "tabPurchase Order Item": 4,
    "tabPurchase Receipt": 0,
    "tabPurchase Invoice": 0,
    "tabPayment Entry": 0,
}


# -- plan: rows from the input and the mapping -----------------------------------------------------


def test_rows_carry_the_owner_email_and_the_scenario_time(out: Path) -> None:
    load_id, rows = plan_rows(FIXTURE, out)
    assert load_id == LOAD_ID
    assert len(rows) == len(MAPPING)
    assert rows[0] == (
        "Purchase Order",
        "PO-0001",
        "emp-0002@bpi.example",
        "2019-03-01 09:00:00.000000",
    )


def test_a_receipt_row_takes_the_receipt_time_and_owner(out: Path) -> None:
    _, rows = plan_rows(FIXTURE, out)
    assert rows[2] == (
        "Purchase Receipt",
        "PR-0001",
        "emp-0001@bpi.example",
        "2019-03-08 08:00:00.000000",
    )


def test_a_mapping_key_that_is_not_in_the_input_is_refused(tmp_path: Path) -> None:
    _write_mapping(tmp_path, _mapping_lines([("po.9999", "Purchase Order", "PO-9")]))
    with pytest.raises(BackfillError, match="not in the input"):
        plan_rows(FIXTURE, tmp_path)


def test_a_doctype_that_does_not_match_its_key_is_refused(tmp_path: Path) -> None:
    _write_mapping(tmp_path, _mapping_lines([("po.0001", "Payment Entry", "PE-9")]))
    with pytest.raises(BackfillError, match="does not match"):
        plan_rows(FIXTURE, tmp_path)


def test_a_missing_mapping_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BackfillError, match="mapping"):
        plan_rows(FIXTURE, tmp_path)


# -- execute: parents, children, and the second run ------------------------------------------------


def test_execute_updates_the_parents_then_the_children(out: Path) -> None:
    _, rows = plan_rows(FIXTURE, out)
    db = FakeDb(BEFORE)
    result = execute(db, rows, LOAD_ID)  # type: ignore[arg-type]
    assert result["rows"] == len(MAPPING)
    assert result["updated"]["tabPurchase Order"] == 2
    assert result["updated"]["tabPurchase Order Item"] == 4
    updates = [s for s in db.statements if s.startswith("UPDATE")]
    assert [_table(s) for s in updates] == [
        "tabPurchase Order",
        "tabPurchase Order Item",
        "tabPurchase Receipt",
        "tabPurchase Receipt Item",
        "tabPurchase Invoice",
        "tabPurchase Invoice Item",
        "tabPayment Entry",
        "tabPayment Entry Reference",
    ]
    for statement in updates:
        assert "JOIN ct_backfill" in statement
        assert "(t.creation, t.owner) <> (b.creation, b.owner)" in statement
    assert "modified" not in " ".join(updates)


def test_execute_writes_one_company_comment_and_commits(out: Path) -> None:
    _, rows = plan_rows(FIXTURE, out)
    db = FakeDb(BEFORE)
    execute(db, rows, LOAD_ID)  # type: ignore[arg-type]
    assert db.comments == [f"CT projection back-fill {LOAD_ID}: rows=8 updated=6"]
    assert db.commits == 1


def test_a_second_run_changes_nothing(out: Path) -> None:
    _, rows = plan_rows(FIXTURE, out)
    db = FakeDb(BEFORE)
    execute(db, rows, LOAD_ID)  # type: ignore[arg-type]
    again = execute(db, rows, LOAD_ID)  # type: ignore[arg-type]
    assert set(again["updated"].values()) == {0}
    assert len(db.comments) == 1  # no second comment when nothing changed


def test_the_temporary_table_is_built_from_every_row(out: Path) -> None:
    _, rows = plan_rows(FIXTURE, out)
    db = FakeDb({})
    execute(db, rows, LOAD_ID)  # type: ignore[arg-type]
    assert len(db.inserted) == len(MAPPING)
    assert db.statements[0] == "DROP TEMPORARY TABLE IF EXISTS ct_backfill"
    assert db.statements[1].startswith("CREATE TEMPORARY TABLE ct_backfill")


def test_run_reads_the_mapping_and_uses_the_frappe_adapter(
    out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = FakeDb(BEFORE)
    monkeypatch.setattr(backfill, "FrappeDb", lambda: db)
    result = backfill.run(FIXTURE, out)
    assert result["rows"] == len(MAPPING)
    assert db.commits == 1


# -- the frappe adapter, against a fake frappe module ----------------------------------------------


def test_frappe_db_runs_sql_comments_and_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any]] = []

    class Doc:
        def insert(self, **kwargs: Any) -> Doc:
            calls.append(("insert", kwargs))
            return self

    def get_doc(record: dict[str, Any]) -> Doc:
        calls.append(("get_doc", record))
        return Doc()

    fake = SimpleNamespace(
        db=SimpleNamespace(
            sql=lambda query, values=(): calls.append(("sql", (query, tuple(values)))) or [(1,)],
            commit=lambda: calls.append(("commit", None)),
        ),
        get_doc=get_doc,
    )
    monkeypatch.setitem(sys.modules, "frappe", fake)
    adapter = FrappeDb()
    assert adapter.sql("SELECT 1", ("x",)) == [(1,)]
    adapter.comment_company("note")
    adapter.commit()
    assert calls[0] == ("sql", ("SELECT 1", ("x",)))
    assert calls[1][0] == "get_doc"
    assert calls[1][1]["reference_name"] == "companyID_0000"
    assert calls[1][1]["content"] == "note"
    assert calls[2] == ("insert", {"ignore_permissions": True})
    assert calls[3] == ("commit", None)
