"""Item facts on the scratch fixture (Phase 4, task 4.8). Live: needs CT_LOGIC_SCRATCH=1."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from ct_logic import config, features

Conn = psycopg.Connection[tuple[object, ...]]


@pytest.fixture(scope="module")
def build_conn(scratch_db: str, settings: dict[str, str]) -> Iterator[Conn]:
    """ct_app with SET ROLE ct_logic, committing (ensure_item_facts commits its rebuild)."""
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
        yield conn
    finally:
        conn.close()


@pytest.fixture(scope="module")
def activities() -> dict[str, tuple[str, ...]]:
    _, names = config.load()
    return dict(names)


@pytest.fixture(scope="module")
def first_build(build_conn: Conn, activities: dict[str, tuple[str, ...]]) -> tuple[bool, datetime]:
    """The first rebuild of the module: the template has no feat.build row, so it must run."""
    return features.ensure_item_facts(build_conn, activities)


def _one(conn: Conn, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return tuple(row)


def _facts(conn: Conn, item_id: str) -> dict[str, Any]:
    cursor = conn.execute("SELECT * FROM feat.item_facts WHERE item_id = %s", (item_id,))
    row = cursor.fetchone()
    assert row is not None, f"no feat.item_facts row for {item_id}"
    names = [column.name for column in cursor.description or []]
    return dict(zip(names, row, strict=True))


UTC_2018 = {"tzinfo": UTC}


def test_first_build_rebuilds(first_build: tuple[bool, datetime]) -> None:
    rebuilt, data_end = first_build
    assert rebuilt is True
    assert data_end.tzinfo is not None


def test_one_row_per_po_item(build_conn: Conn, first_build: tuple[bool, datetime]) -> None:
    items = _one(build_conn, "SELECT count(*) FROM ont.po_item")[0]
    facts = _one(build_conn, "SELECT count(*) FROM feat.item_facts")[0]
    assert facts == items
    assert items > 0


def test_build_row_records_the_fingerprint_and_data_end(
    build_conn: Conn, first_build: tuple[bool, datetime]
) -> None:
    _, data_end = first_build
    fingerprint, stored_end, rows_out = _one(
        build_conn,
        "SELECT data_fingerprint, data_end, rows_out FROM feat.build WHERE name = 'item_facts'",
    )
    assert fingerprint == features.fingerprint(build_conn)
    assert stored_end == data_end
    latest_ok = _one(
        build_conn, "SELECT max(occurred_at) FROM ont.process_event WHERE ts_quality = 'OK'"
    )[0]
    assert data_end == latest_ok
    assert rows_out == _one(build_conn, "SELECT count(*) FROM feat.item_facts")[0]


def test_clear_is_the_payment_of_r2_a(build_conn: Conn, first_build: tuple[bool, datetime]) -> None:
    facts = _facts(build_conn, "poi.bpi.R2-A")
    assert facts["clear_first_at"] == datetime(2018, 4, 5, 10, tzinfo=UTC)
    assert facts["gr_first_at"] == datetime(2018, 4, 10, 10, tzinfo=UTC)
    assert facts["item_type"] == "Standard"


def test_r4_evidence_of_the_vendor_invoice(
    build_conn: Conn, first_build: tuple[bool, datetime]
) -> None:
    facts = _facts(build_conn, "poi.bpi.R4-A")
    assert facts["r4_ev_at"] == datetime(2018, 6, 1, 10, tzinfo=UTC)
    assert facts["r4_ev_tsq"] == "OK"
    assert facts["c_at"] == datetime(2018, 6, 13, 10, tzinfo=UTC)


def test_r4_evidence_keeps_the_pre_2018_quality(
    build_conn: Conn, first_build: tuple[bool, datetime]
) -> None:
    facts = _facts(build_conn, "poi.bpi.R4-C")
    assert facts["r4_ev_tsq"] == "PRE_2018"
    assert facts["pre2018_first_at"] == datetime(1948, 1, 26, tzinfo=UTC)


def test_invoice_time_ignores_the_cancelled_invoice(
    build_conn: Conn, first_build: tuple[bool, datetime]
) -> None:
    facts = _facts(build_conn, "poi.bpi.R1-F")
    expected = _one(
        build_conn,
        "SELECT min(posted_at) FROM ont.invoice WHERE po_item_id = %s AND status <> 'CANCELLED'",
        ("poi.bpi.R1-F",),
    )[0]
    assert facts["inv_first_at"] == expected
    cancelled = _one(
        build_conn,
        "SELECT posted_at FROM ont.invoice WHERE po_item_id = %s AND status = 'CANCELLED'",
        ("poi.bpi.R1-F",),
    )[0]
    assert facts["inv_first_at"] != cancelled


def test_create_event_and_po_time(build_conn: Conn, first_build: tuple[bool, datetime]) -> None:
    facts = _facts(build_conn, "poi.bpi.R1-A")
    assert facts["c_event"] == "evt.bpi.R1-A.2"
    assert facts["c_at"] == datetime(2018, 2, 1, 10, tzinfo=UTC)
    assert facts["po_c_at"] == datetime(2018, 2, 1, 10, tzinfo=UTC)


def test_sim_item_uses_the_simulated_create_name(
    build_conn: Conn, first_build: tuple[bool, datetime]
) -> None:
    facts = _facts(build_conn, "poi.sim.SIM-G")
    assert facts["src_system"] == "sim"
    assert facts["c_event"] == "evt.sim.SIM-G.1"
    assert facts["pr_id"] is None
    assert facts["gr_first_at"] == datetime(2018, 3, 5, 10, tzinfo=UTC)


def test_price_changes_are_counted(build_conn: Conn, first_build: tuple[bool, datetime]) -> None:
    assert _facts(build_conn, "poi.bpi.R6-A")["n_price_change"] == 1
    assert _facts(build_conn, "poi.bpi.R6-A")["approval_first_at"] == datetime(
        2018, 3, 2, 10, tzinfo=UTC
    )
    assert _facts(build_conn, "poi.bpi.R1-A")["n_price_change"] == 0


def test_stream_returns_the_table_rows(
    build_conn: Conn, first_build: tuple[bool, datetime], activities: dict[str, tuple[str, ...]]
) -> None:
    streamed = list(
        features.stream(build_conn, "item_facts.sql", features.activity_params(activities))
    )
    stored = _one(build_conn, "SELECT count(*) FROM feat.item_facts")[0]
    assert len(streamed) == stored
    assert {row["item_id"] for row in streamed} == {
        row[0] for row in build_conn.execute("SELECT item_id FROM feat.item_facts").fetchall()
    }


def test_second_call_is_a_no_op(
    build_conn: Conn, first_build: tuple[bool, datetime], activities: dict[str, tuple[str, ...]]
) -> None:
    rebuilt, data_end = features.ensure_item_facts(build_conn, activities)
    assert rebuilt is False
    assert data_end == first_build[1]


def test_classes_read_the_catalog(build_conn: Conn, first_build: tuple[bool, datetime]) -> None:
    catalog = features.classes(build_conn)
    assert catalog[("employee", "approval_limit_eur")] == "synthetic"
    assert catalog[("invoice", "amount_eur")] == "observed"


def test_owner_change_to_a_hash_forces_a_rebuild(
    build_conn: Conn,
    owner_conn: Conn,
    first_build: tuple[bool, datetime],
    activities: dict[str, tuple[str, ...]],
) -> None:
    original = _one(
        owner_conn, "SELECT _ont_hash FROM ont.po_item WHERE id = %s", ("poi.bpi.R1-A",)
    )[0]
    changed = "0" * 64
    owner_conn.execute(
        "UPDATE ont.po_item SET _ont_hash = %s WHERE id = %s", (changed, "poi.bpi.R1-A")
    )
    owner_conn.commit()
    try:
        rebuilt, _ = features.ensure_item_facts(build_conn, activities)
        assert rebuilt is True
    finally:
        owner_conn.execute(
            "UPDATE ont.po_item SET _ont_hash = %s WHERE id = %s", (original, "poi.bpi.R1-A")
        )
        owner_conn.commit()
    rebuilt_again, _ = features.ensure_item_facts(build_conn, activities)
    assert rebuilt_again is True
