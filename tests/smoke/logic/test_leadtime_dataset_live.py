"""The lead-time dataset on the scratch fixture (Phase 4, task 4.11; PHASE_4_PLAN sections 3.13, 8).

Live, CT_LOGIC_SCRATCH=1. The module builds feat.item_facts once (committed, on its own copy of the
scratch database), then each test reads the dataset inside the logic_conn transaction.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal

import psycopg
import pytest

from ct_logic import config, features
from ct_logic.leadtime import dataset

Conn = psycopg.Connection[tuple[object, ...]]


@pytest.fixture(scope="module")
def activities() -> dict[str, tuple[str, ...]]:
    _, names = config.load()
    return dict(names)


@pytest.fixture(scope="module")
def data_end(
    scratch_db: str, settings: dict[str, str], activities: dict[str, tuple[str, ...]]
) -> Iterator[datetime]:
    """Rebuild feat.item_facts on the scratch copy (committed) and return feat.build.data_end."""
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=scratch_db,
        user=settings.get("PG_APP_USER", "ct_app"),
        password=settings["PG_APP_PASSWORD"],
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET ROLE ct_logic")
        _, end = features.ensure_item_facts(conn, activities)
        yield end
    finally:
        conn.close()


def _rows(conn: Conn, activities: dict[str, tuple[str, ...]], end: datetime) -> dataset.Dataset:
    return dataset.load(conn, activities, end)


def test_the_rows_are_sorted_by_item_id(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    ids = [str(row["item_id"]) for row in _rows(logic_conn, activities, data_end).rows]
    assert ids
    assert ids == sorted(ids)


def test_every_row_is_a_target_inside_the_horizon(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    for row in _rows(logic_conn, activities, data_end).rows:
        lead = row["lead_days"]
        assert isinstance(lead, Decimal)
        assert Decimal(0) <= lead <= Decimal(180)
        assert row["gr_first_at"] >= row["c_at"]  # type: ignore[operator]
        assert row["c_at"] + timedelta(days=180) <= data_end  # type: ignore[operator]


def test_every_population_item_is_counted_once(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    result = _rows(logic_conn, activities, data_end)
    assert result.considered > 0
    assert result.considered == len(result.rows) + sum(result.excluded.values())
    assert set(result.excluded) == set(dataset.REASONS)


def test_the_lead_of_r1_a_is_32_days(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    rows = {row["item_id"]: row for row in _rows(logic_conn, activities, data_end).rows}
    row = rows["poi.bpi.R1-A"]
    assert row["lead_days"] == Decimal("32.0000")  # order 02-01 10:00, receipt 03-05 10:00
    assert row["month"] == 2
    assert row["value_band"] == 2  # 1000.00 EUR


def test_the_lead_of_r2_a_is_68_days(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    rows = {row["item_id"]: row for row in _rows(logic_conn, activities, data_end).rows}
    assert rows["poi.bpi.R2-A"]["lead_days"] == Decimal("68.0000")  # 02-01 10:00 to 04-10 10:00


def test_an_item_whose_receipt_is_tied_is_bad_ts_not_a_target(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    # R2-B's payment and receipt share one timestamp (TS_TIED), so its receipt is not usable.
    result = _rows(logic_conn, activities, data_end)
    assert "poi.bpi.R2-B" not in {row["item_id"] for row in result.rows}
    assert result.excluded["bad_ts"] >= 1


def test_two_calls_give_the_same_sha256(
    logic_conn: Conn, activities: dict[str, tuple[str, ...]], data_end: datetime
) -> None:
    first = _rows(logic_conn, activities, data_end)
    second = _rows(logic_conn, activities, data_end)
    assert dataset.dataset_sha256(first.rows) == dataset.dataset_sha256(second.rows)
    assert len(dataset.dataset_sha256(first.rows)) == 64
    assert first.excluded == second.excluded
