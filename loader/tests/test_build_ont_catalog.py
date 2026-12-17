"""The 0008 catalog migration (Phase 3, task 3.8; spec section 7.6 and the 11.2 change request).

0008 must (a) restate supplier.name as observed in the same INSERT ... ON CONFLICT form as 0006, so
the provenance export sees the change, and (b) give source_field to every column the builder or the
simulated-log loader writes. The rows must name existing 0006 columns, or the UPDATE does nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

from ct_dataplane.bridge.provenance import MIGRATION, parse_catalog, parse_tables
from ct_loader.build_ont.types import COLUMNS, TABLE_ORDER

ROOT = Path(__file__).resolve().parents[2]
CATALOG_0008 = ROOT / "infra" / "postgres" / "migrations" / "0008_ont_catalog_bpi.sql"
# Columns the simulated-log loader (3.5) writes that the BPI builder does not: the exception rows.
SIM_ONLY_TABLES = ("exception",)

_UPDATE_ROW = re.compile(r"\('(\w+)', '(\w+)', ('(?:[^']|'')*'|NULL), ('(?:[^']|'')*'|NULL)\)")


def _sql() -> str:
    return CATALOG_0008.read_text(encoding="utf-8")


def _sql_text(literal: str) -> str | None:
    """A SQL string literal without its quotes ('' is one quote); NULL is None."""
    if literal == "NULL":
        return None
    return literal[1:-1].replace("''", "'")


def _update_rows(sql: str) -> dict[tuple[str, str], tuple[str | None, str | None]]:
    """(object_type, name) -> (source_field, transform_ref) of each row of the VALUES list."""
    values = sql[sql.index("FROM (VALUES") : sql.index("WHERE p.object_type = v.object_type")]
    rows: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    for match in _UPDATE_ROW.finditer(values):
        table, name, source, transform = match.groups()
        rows[(table, name)] = (_sql_text(source), _sql_text(transform))
    return rows


def test_0008_exists_and_is_idempotent_text() -> None:
    sql = _sql()
    assert "UPDATE ont.property AS p" in sql
    assert "ON CONFLICT (object_type, name) DO UPDATE" in sql


def test_supplier_name_is_restated_as_observed_in_the_0006_form() -> None:
    sql = _sql()
    restated = [
        row for row in parse_catalog(sql) if (row.object_type, row.name) == ("supplier", "name")
    ]
    assert len(restated) == 1
    row = restated[0]
    assert row.datatype == "String"
    assert row.provenance_class == "observed"
    assert row.source_system == "bpi"
    assert row.source_field is None and row.transform_ref is None


def test_supplier_name_is_observed_in_the_0006_file() -> None:
    before = [
        row
        for row in parse_catalog(MIGRATION.read_text(encoding="utf-8"))
        if (row.object_type, row.name) == ("supplier", "name")
    ]
    assert before[0].provenance_class == "synthetic"


def test_every_builder_and_sim_column_has_a_source_field() -> None:
    rows = _update_rows(_sql())
    declared = parse_tables(MIGRATION.read_text(encoding="utf-8"))
    tables = [name for name in TABLE_ORDER] + list(SIM_ONLY_TABLES)
    for table in tables:
        for column in declared[table]:
            name = column.name
            assert (table, name) in rows, f"{table}.{name} has no 0008 row"
            source, _ = rows[(table, name)]
            assert source and source != "NULL", f"{table}.{name} has an empty source_field"


def test_every_update_names_an_existing_0006_column() -> None:
    rows = _update_rows(_sql())
    declared = parse_tables(MIGRATION.read_text(encoding="utf-8"))
    for table, name in rows:
        assert name in {column.name for column in declared[table]}, f"{table}.{name}"


def test_builder_columns_are_the_table_order_columns() -> None:
    declared = parse_tables(MIGRATION.read_text(encoding="utf-8"))
    for table in TABLE_ORDER:
        assert COLUMNS[table] == tuple(column.name for column in declared[table])


def test_derived_builder_columns_name_the_select() -> None:
    rows = _update_rows(_sql())
    _, transform = rows[("purchase_order", "grand_total_eur")]
    assert transform == "ct_loader.build_ont.sql:SELECT_SQL[purchase_order]"
    _, transform = rows[("process_event", "_ont_hash")]
    assert transform == "ct_dataplane.bridge.ont_hash"
