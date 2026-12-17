"""Set-based upserts (Phase 3, task 3.2; used by 3.4, 3.5 and 3.8). Fake cursors only: the live
merge is exercised by tests/smoke/test_stage_xes_live.py and tests/smoke/test_stg_bpi_live.py."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ct_dataplane.bridge.ont_hash import ont_hash
from ct_loader import upsert
from ct_loader.runlog import TableCounts
from ct_loader.upsert import (
    ORG_ID,
    copy_rows,
    ensure_org,
    hash_row,
    merge,
    merge_sql,
    stale,
    temp_like,
)


class FakeCopy:
    def __init__(self, sink: list[tuple[object, ...]]) -> None:
        self._sink = sink

    def __enter__(self) -> FakeCopy:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def write_row(self, row: tuple[object, ...]) -> None:
        self._sink.append(tuple(row))


class FakeCursor:
    """Records every statement; fetchone() returns the canned rows in order."""

    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.sql: list[str] = []
        self.rows: list[tuple[object, ...]] = list(rows or [])
        self.copy_sql: list[str] = []
        self.copied: list[tuple[object, ...]] = []

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        self.sql.append(sql)
        return self

    def fetchone(self) -> tuple[object, ...]:
        return self.rows.pop(0)

    def copy(self, sql: str) -> FakeCopy:
        self.copy_sql.append(sql)
        return FakeCopy(self.copied)


EXPECTED_MERGE = (
    """WITH up AS (
    INSERT INTO stg.bpi_case AS o (case_id, vendor, _row_hash)
    SELECT case_id, vendor, _row_hash FROM tmp_stg_bpi_case
    ON CONFLICT (case_id) DO UPDATE SET vendor = EXCLUDED.vendor, _row_hash = EXCLUDED._row_hash
    WHERE (o._row_hash) IS DISTINCT FROM (EXCLUDED._row_hash)
    RETURNING (xmax = 0) AS ins
)
SELECT count(*) FILTER (WHERE ins), count(*) FILTER (WHERE NOT ins), """
    "(SELECT count(*) FROM tmp_stg_bpi_case) FROM up;"
)


def _merge_args(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "target": "stg.bpi_case",
        "temp": "tmp_stg_bpi_case",
        "columns": ("case_id", "vendor", "_row_hash"),
        "key": "case_id",
        "compare": ("_row_hash",),
    }
    args.update(overrides)
    return args


def test_merge_sql_for_a_three_column_table() -> None:
    assert merge_sql(**_merge_args()) == EXPECTED_MERGE


def test_merge_sql_keeps_the_columns_named_in_keep_on_update() -> None:
    sql = merge_sql(**_merge_args(keep_on_update=("vendor",)))
    assert "vendor = EXCLUDED.vendor" not in sql
    assert "_row_hash = EXCLUDED._row_hash" in sql
    assert "ON CONFLICT (case_id) DO UPDATE SET _row_hash = EXCLUDED._row_hash" in sql


def test_merge_sql_compares_several_columns_as_a_row() -> None:
    sql = merge_sql(**_merge_args(compare=("_row_hash", "vendor")))
    assert (
        "WHERE (o._row_hash, o.vendor) IS DISTINCT FROM (EXCLUDED._row_hash, EXCLUDED.vendor)"
        in sql
    )


def test_merge_sql_with_a_composite_key() -> None:
    sql = merge_sql(
        target="stg.sim_e2o",
        temp="tmp_stg_sim_e2o",
        columns=("event_id", "object_id", "qualifier", "ordinal"),
        key=("event_id", "object_id", "qualifier"),
        compare=("ordinal",),
    )
    assert (
        "ON CONFLICT (event_id, object_id, qualifier) DO UPDATE SET ordinal = EXCLUDED.ordinal"
        in sql
    )


def test_merge_sql_does_nothing_when_no_column_can_change() -> None:
    sql = merge_sql(
        target="ont.organization",
        temp="tmp_ont_organization",
        columns=("id",),
        key="id",
        compare=("id",),
    )
    assert "ON CONFLICT (id) DO NOTHING" in sql
    assert "DO UPDATE" not in sql
    assert "WHERE (" not in sql


@pytest.mark.parametrize(
    "overrides",
    [
        {"target": "stg.bpi_case; DROP TABLE x"},
        {"temp": "tmp x"},
        {"columns": ("case_id", "Vendor")},
        {"key": "missing_column"},
        {"compare": ("bad-name",)},
        {"keep_on_update": ("no spaces",)},
    ],
)
def test_bad_identifiers_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"identifier|not in the column list|plain"):
        merge_sql(**_merge_args(**overrides))


def test_merge_counts_inserted_updated_and_unchanged() -> None:
    cursor = FakeCursor([(10,), (2, 3, 10)])
    counts = merge(cursor, **_merge_args())
    assert counts == TableCounts(inserted=2, updated=3, unchanged=5, stale=0)
    assert cursor.sql[0] == "SELECT count(*) FROM tmp_stg_bpi_case"
    assert cursor.sql[1] == EXPECTED_MERGE


def test_merge_analyzes_a_large_temp_table_first() -> None:
    cursor = FakeCursor([(10_001,), (10_001, 0, 10_001)])
    merge(cursor, **_merge_args())
    assert cursor.sql[1] == "ANALYZE tmp_stg_bpi_case"
    assert cursor.sql[2] == EXPECTED_MERGE


def test_merge_does_not_analyze_at_exactly_ten_thousand_rows() -> None:
    cursor = FakeCursor([(10_000,), (0, 0, 10_000)])
    merge(cursor, **_merge_args())
    assert all(not sql.startswith("ANALYZE") for sql in cursor.sql)


def test_merge_refuses_a_key_that_is_not_a_column() -> None:
    with pytest.raises(ValueError, match="not in the column list"):
        merge(FakeCursor([]), **_merge_args(key="vendor_id"))


def test_merge_refuses_an_empty_key() -> None:
    with pytest.raises(ValueError, match="key"):
        merge(FakeCursor([]), **_merge_args(key=()))


def test_temp_like_creates_a_dropped_on_commit_copy() -> None:
    cursor = FakeCursor()
    assert temp_like(cursor, "stg.bpi_case") == "tmp_stg_bpi_case"
    # ON COMMIT DROP does not fire at a savepoint, so a second run inside one outer transaction
    # would find the table still there: it is dropped first.
    assert cursor.sql == [
        "DROP TABLE IF EXISTS pg_temp.tmp_stg_bpi_case",
        "CREATE TEMP TABLE tmp_stg_bpi_case (LIKE stg.bpi_case INCLUDING DEFAULTS) ON COMMIT DROP",
    ]


def test_temp_like_refuses_a_bad_table_name() -> None:
    with pytest.raises(ValueError, match="plain SQL identifier"):
        temp_like(FakeCursor(), "stg.bpi case")


def test_copy_rows_streams_every_row_and_counts_them() -> None:
    cursor = FakeCursor()
    written = copy_rows(cursor, "tmp_x", ("a", "b"), [(1, "x"), (2, None)])
    assert written == 2
    assert cursor.copy_sql == ["COPY tmp_x (a, b) FROM STDIN"]
    assert cursor.copied == [(1, "x"), (2, None)]


def test_copy_rows_never_reads_a_row_while_a_copy_is_open() -> None:
    """A lazy source (a server-side cursor on the same connection) needs the connection lock,
    which an open COPY holds: reading inside the COPY deadlocks (seen live in the synth layer)."""
    state = {"open": False}

    class GuardedCopy(FakeCopy):
        def __enter__(self) -> FakeCopy:
            state["open"] = True
            return self

        def __exit__(self, *exc: object) -> None:
            state["open"] = False

    class GuardedCursor(FakeCursor):
        def copy(self, sql: str) -> FakeCopy:
            self.copy_sql.append(sql)
            return GuardedCopy(self.copied)

    def source() -> Any:
        for number in range(upsert.COPY_BATCH + 1):
            assert not state["open"], "row read while a COPY was open"
            yield (number, "x")

    cursor = GuardedCursor()
    written = copy_rows(cursor, "tmp_x", ("a", "b"), source())

    assert written == upsert.COPY_BATCH + 1
    assert len(cursor.copied) == upsert.COPY_BATCH + 1
    assert len(cursor.copy_sql) == 2


def test_copy_rows_refuses_a_bad_column() -> None:
    with pytest.raises(ValueError, match="plain SQL identifier"):
        copy_rows(FakeCursor(), "tmp_x", ("a", "B"), [])


def test_stale_counts_target_rows_missing_from_the_temp() -> None:
    cursor = FakeCursor([(3,)])
    assert (
        stale(
            cursor,
            target="stg.bpi_case",
            temp="tmp_stg_bpi_case",
            key="case_id",
            scope_sql="TRUE",
        )
        == 3
    )
    assert cursor.sql == [
        "SELECT count(*) FROM stg.bpi_case AS t WHERE TRUE AND NOT EXISTS "
        "(SELECT 1 FROM tmp_stg_bpi_case AS s WHERE t.case_id = s.case_id)"
    ]


def test_stale_joins_every_key_column() -> None:
    cursor = FakeCursor([(0,)])
    stale(
        cursor,
        target="stg.sim_e2o",
        temp="tmp_stg_sim_e2o",
        key=("event_id", "object_id"),
        scope_sql="_src_system = 'sim'",
    )
    assert "WHERE t.event_id = s.event_id AND t.object_id = s.object_id)" in cursor.sql[0]


def test_org_id_is_the_one_control_tower_organization() -> None:
    assert ORG_ID == "org.ct.main"


def test_hash_row_matches_ont_hash_and_drops_bookkeeping() -> None:
    row: dict[str, object] = {
        "id": ORG_ID,
        "_src_system": "ct",
        "_src_record_id": "main",
        "name": "Control Tower",
        "_load_id": "land-20261213T090507Z",
        "_loaded_at": datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC),
        "_ont_hash": "not-a-hash",
    }
    expected = ont_hash(
        "Organization",
        {"id": ORG_ID, "srcSystem": "ct", "srcRecordId": "main", "name": "Control Tower"},
    )
    assert hash_row("Organization", row) == expected


def test_ensure_org_upserts_the_one_organization_row() -> None:
    loaded_at = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
    cursor = FakeCursor([(1,), (1, 0, 1)])
    counts = ensure_org(cursor, load_id="build_ont-20261213T090507Z", loaded_at=loaded_at)
    assert counts == TableCounts(inserted=1, updated=0, unchanged=0, stale=0)
    assert cursor.sql[1] == (
        "CREATE TEMP TABLE tmp_ont_organization (LIKE ont.organization INCLUDING DEFAULTS) "
        "ON COMMIT DROP"
    )
    assert cursor.copy_sql == [
        "COPY tmp_ont_organization (id, _src_system, _src_record_id, name, _load_id, "
        "_loaded_at, _ont_hash) FROM STDIN"
    ]
    expected_hash = ont_hash(
        "Organization",
        {"id": ORG_ID, "srcSystem": "ct", "srcRecordId": "main", "name": "Control Tower"},
    )
    assert cursor.copied == [
        (
            ORG_ID,
            "ct",
            "main",
            "Control Tower",
            "build_ont-20261213T090507Z",
            loaded_at,
            expected_hash,
        )
    ]
    assert "ON CONFLICT (id) DO UPDATE SET" in cursor.sql[-1]


def test_module_exports_the_documented_names() -> None:
    for name in ("temp_like", "copy_rows", "merge", "merge_sql", "stale", "ensure_org", "hash_row"):
        assert callable(getattr(upsert, name))
