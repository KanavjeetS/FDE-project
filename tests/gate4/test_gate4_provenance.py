"""Gate 4, G4.6: provenance of every exception and feature (PHASE_4_PLAN section 9.1; task 4.21).

Constraint: every feature carries its sources (DESIGN section 6). Each exception has a detail row
with a feature_classes entry per feature; relies_on_synthetic follows the classes; each engine row
is written by source 'ct' under a recorded run, with the _ont_hash of ct_loader; every feat column
has a feat.property row (derived). Read only.
"""

from __future__ import annotations

from typing import Any

import pytest

from ct_loader.upsert import hash_row
from gate4.gate4_support import (
    SYNTHETIC_CLASSES,
    Conn,
    dict_rows,
    one,
    require_end_run,
    require_table,
    rows,
)

DETAIL_SQL = (
    "SELECT exception_id, features, feature_classes, relies_on_synthetic "
    "FROM ops.exception_detail ORDER BY exception_id"
)
# Every exception with its detail flag: an exception with a detail row is an engine exception.
EXCEPTION_SQL = (
    "SELECT e.*, d.exception_id IS NOT NULL AS has_detail "
    "FROM ont.exception AS e LEFT JOIN ops.exception_detail AS d ON d.exception_id = e.id "
    "ORDER BY e.id"
)
# Every column of the feat tables (but the catalog itself) and of ops.exception_detail (4.2).
CATALOG_COLUMNS_SQL = (
    "SELECT table_schema || '.' || table_name, column_name FROM information_schema.columns "
    "WHERE (table_schema = 'feat' AND table_name <> 'property') "
    "OR (table_schema = 'ops' AND table_name = 'exception_detail') ORDER BY 1, 2"
)


@pytest.fixture
def prov(owner: Conn) -> Conn:
    require_table(owner, "ops.exception_detail", "make db-migrate")
    require_end_run(owner)
    return owner


def _exceptions(conn: Conn) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(every ont.exception row with its has_detail flag, the engine's rows as the table stores
    them, without the flag)."""
    everything = dict_rows(conn, EXCEPTION_SQL)
    engine = [
        {key: value for key, value in row.items() if key != "has_detail"}
        for row in everything
        if row["has_detail"]
    ]
    return everything, engine


def test_g4_6_every_exception_has_a_detail_row(prov: Conn) -> None:
    """G4.6 passes when: "Every exception has a detail row"."""
    missing = one(
        prov,
        "SELECT count(*) FROM ont.exception AS e "
        "WHERE NOT EXISTS (SELECT 1 FROM ops.exception_detail AS d WHERE d.exception_id = e.id)",
    )
    assert missing == 0, f"{missing} exceptions have no detail row"


def test_g4_6_every_feature_has_a_class(prov: Conn) -> None:
    """G4.6 passes when: "every features key has a feature_classes entry"."""
    details = dict_rows(prov, DETAIL_SQL)
    bad = [row for row in details if set(row["features"]) != set(row["feature_classes"])]
    assert bad == [], f"{len(bad)} details have features without a class (or the reverse)"


def test_g4_6_relies_on_synthetic_is_true_exactly_when_a_class_is_synthetic(prov: Conn) -> None:
    """G4.6 passes when: "relies_on_synthetic is true exactly when a class is synthetic or
    assigned_for_teaching"."""
    details = dict_rows(prov, DETAIL_SQL)
    wrong = [
        row["exception_id"]
        for row in details
        if bool(row["relies_on_synthetic"])
        != any(value in SYNTHETIC_CLASSES for value in row["feature_classes"].values())
    ]
    assert wrong == [], f"{len(wrong)} details disagree with their feature classes"


def test_g4_6_every_engine_row_has_ct_source(prov: Conn) -> None:
    """G4.6 passes when: every ont.exception row from the engine has _src_system 'ct'."""
    everything, engine = _exceptions(prov)
    assert engine, "no engine exception is recorded"
    wrong = [row["id"] for row in engine if row["_src_system"] != "ct"]
    assert wrong == [], f"{len(wrong)} engine exceptions do not have _src_system 'ct'"
    stray = [
        row["id"] for row in everything if row["_src_system"] == "ct" and not row["has_detail"]
    ]
    assert stray == [], f"{len(stray)} 'ct' exceptions have no detail row"


def test_g4_6_engine_rows_carry_a_recorded_run_and_the_loader_hash(prov: Conn) -> None:
    """G4.6 passes when: every engine exception has a _load_id that is an ops.logic_run and an
    _ont_hash equal to ct_loader's hash_row("Exception", row)."""
    run_ids = {row[0] for row in rows(prov, "SELECT run_id FROM ops.logic_run")}
    _, engine = _exceptions(prov)
    unknown_run = [row["id"] for row in engine if row["_load_id"] not in run_ids]
    assert unknown_run == [], f"{len(unknown_run)} exceptions name no logic run"
    bad_hash = [row["id"] for row in engine if row["_ont_hash"] != hash_row("Exception", row)]
    assert bad_hash == [], f"{len(bad_hash)} exceptions carry a stale or foreign _ont_hash"


def test_g4_6_every_feat_column_has_a_derived_property_row(owner: Conn) -> None:
    """G4.6 passes when: "every feat.* column has a feat.property row" (class derived)."""
    require_table(owner, "feat.property", "make db-migrate")
    catalog = {
        (table, column): cls
        for table, column, cls in rows(
            owner, "SELECT table_name, column_name, provenance_class FROM feat.property"
        )
    }
    columns = rows(owner, CATALOG_COLUMNS_SQL)
    missing = [f"{table}.{column}" for table, column in columns if (table, column) not in catalog]
    assert missing == [], f"columns without a feat.property row: {missing}"
    not_derived = [
        f"{table}.{column}" for table, column in columns if catalog[(table, column)] != "derived"
    ]
    assert not_derived == [], f"columns whose class is not derived: {not_derived}"
