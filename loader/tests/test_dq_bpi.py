"""DQ flags for the typed event tables (Phase 3, task 3.7). Pure checks; the live checks are in
tests/smoke/test_dq_bpi_live.py.

Flags only: the SQL sets ts_quality and tie_group and never touches a source column.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ct_loader import dq_bpi
from ct_loader.dq_bpi import BPI_FUTURE_AFTER, flag_sql


def test_bpi_future_after_constant() -> None:
    assert datetime(2020, 1, 1, tzinfo=UTC) == BPI_FUTURE_AFTER


def test_flag_sql_precedence_text() -> None:
    sql = flag_sql("bpi_event")
    # One CASE, PRE_2018 first, then FUTURE, TIED, OK (precedence of spec section 5).
    pre = sql.index("THEN 'PRE_2018'")
    future = sql.index("THEN 'FUTURE'")
    tied = sql.index("THEN 'TIED'")
    ok = sql.index("ELSE 'OK'")
    assert pre < future < tied < ok
    assert "WHEN occurred_at < timestamptz '2018-01-01 00:00:00+00' THEN 'PRE_2018'" in sql
    assert "WHEN occurred_at >= %(future_after)s THEN 'FUTURE'" in sql
    assert "WHEN n > 1 THEN 'TIED'" in sql


def test_flag_sql_windows_over_case_and_timestamp() -> None:
    sql = flag_sql("bpi_event")
    assert "PARTITION BY case_id, occurred_at" in sql
    assert "case_id || '@'" in sql
    assert "to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')" in sql


def test_flag_sql_only_writes_the_two_flag_columns() -> None:
    for table in ("bpi_event", "sim_event"):
        sql = flag_sql(table)  # type: ignore[arg-type]
        assert sql.count("SET ") == 1
        assert "SET ts_quality = c.q, tie_group = c.g" in sql
        assert "IS DISTINCT FROM (c.q, c.g)" in sql


def test_sim_flag_sql_ties_on_the_shared_object() -> None:
    sql = flag_sql("sim_event")
    assert "FROM stg.sim_e2o" in sql
    assert "PARTITION BY x.object_id, e.occurred_at" in sql
    assert "min(" in sql  # the smallest object_id@ts group wins
    assert "WHEN g IS NOT NULL THEN 'TIED'" in sql


@pytest.mark.parametrize("table", ["bpi_case", "stg.bpi_event", "", "sim_event; DROP TABLE x"])
def test_flag_sql_refuses_any_other_table(table: str) -> None:
    with pytest.raises(ValueError, match="table"):
        flag_sql(table)  # type: ignore[arg-type]


def test_future_parameter_is_named_not_formatted() -> None:
    for table in ("bpi_event", "sim_event"):
        sql = flag_sql(table)  # type: ignore[arg-type]
        assert "%(future_after)s" in sql
        assert "2020" not in sql  # the constant is passed as a parameter, never written in SQL


def test_module_exports_the_documented_names() -> None:
    for name in ("apply", "summary", "flag_sql", "main"):
        assert callable(getattr(dq_bpi, name))
