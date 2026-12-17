"""Live check of the BPI stg tables, the loader role and the land function (Phase 3, task 3.2).

Migration 0007 is applied by `make db-migrate`. These tests read the catalog and check the grants of
ct_loader from both sides: the owner (to read the catalog and to apply the file twice) and the
application login ct_app, which reaches ct_loader only through SET ROLE. Every test runs inside a
transaction that is rolled back, so the database keeps no probe rows. Needs `make env` and
`make db-migrate`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import psycopg.errors
import pytest

from ct_dataplane.bridge.keys import make_key
from ct_dataplane.db import connect_app
from ct_loader.db import connect_loader

Conn = psycopg.Connection[tuple[object, ...]]

EXPECTED_TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "stg.bpi_case": (
        (
            "case_id",
            "purchasing_document",
            "item",
            "company",
            "vendor",
            "vendor_name",
            "document_type",
            "item_type",
            "item_category",
            "spend_area_text",
            "sub_spend_area_text",
            "spend_classification_text",
            "gr_based_inv_verif",
            "goods_receipt",
            "source",
            "doc_category_name",
            "attrs",
            "_load_id",
            "_loaded_at",
            "_row_hash",
        ),
        ("bpi_case_pkey", "bpi_case_row_hash_check"),
    ),
    "stg.bpi_event": (
        (
            "event_id",
            "case_id",
            "seq",
            "activity",
            "ts_raw",
            "occurred_at",
            "user_code",
            "org_resource",
            "net_worth_raw",
            "net_worth_eur",
            "attrs",
            "ts_quality",
            "tie_group",
            "_load_id",
            "_loaded_at",
            "_row_hash",
        ),
        (
            "bpi_event_case_fk",
            "bpi_event_case_seq_key",
            "bpi_event_pkey",
            "bpi_event_row_hash_check",
            "bpi_event_seq_check",
            "bpi_event_ts_quality_check",
        ),
    ),
    "stg.ocel_object": (
        ("object_id", "object_type", "attrs", "_load_id", "_loaded_at", "_row_hash"),
        ("ocel_object_pkey",),
    ),
    "stg.ocel_event": (
        (
            "event_id",
            "event_type",
            "ts_raw",
            "occurred_at",
            "attrs",
            "_load_id",
            "_loaded_at",
            "_row_hash",
        ),
        ("ocel_event_pkey",),
    ),
    "stg.ocel_e2o": (
        ("event_id", "object_id", "qualifier", "_load_id", "_loaded_at"),
        ("ocel_e2o_event_fk", "ocel_e2o_pkey"),
    ),
    "stg.sim_object": (
        ("object_id", "object_type", "attrs", "_load_id", "_loaded_at", "_row_hash"),
        ("sim_object_pkey", "sim_object_type_check"),
    ),
    "stg.sim_event": (
        (
            "event_id",
            "event_no",
            "event_type",
            "ts_raw",
            "occurred_at",
            "user_code",
            "cost_center",
            "location",
            "attrs",
            "ts_quality",
            "tie_group",
            "_load_id",
            "_loaded_at",
            "_row_hash",
        ),
        ("sim_event_no_key", "sim_event_pkey", "sim_event_ts_quality_check"),
    ),
    "stg.sim_e2o": (
        ("event_id", "object_id", "qualifier", "ordinal", "_load_id", "_loaded_at"),
        ("sim_e2o_event_fk", "sim_e2o_object_fk", "sim_e2o_pkey"),
    ),
    "ops.load_run": (
        (
            "load_id",
            "step",
            "source_system",
            "file_sha256",
            "started_at",
            "finished_at",
            "status",
            "counts",
        ),
        (
            "load_run_pkey",
            "load_run_sha_check",
            "load_run_status_check",
            "load_run_step_check",
        ),
    ),
}

NATURALS: tuple[str, ...] = (
    "4500000001_00010",
    "a b",
    "x:y",
    "a#b",
    "a/b",
    "café",
    "A.B@C-1",
    "tab\there",
    "p'q",
    '"quoted"',
    "semi;colon",
    "100%",
    "under_score",
    "a\\b",
    "ümlaut",
    "x y z",
    "ÄÖÜ",
    "1.2.3",
    "mix:ed/#é ",
    "emoji😀",
)


@pytest.fixture
def loader(settings: dict[str, str]) -> Iterator[Conn]:
    """ct_app logs in and SET ROLE ct_loader (the only way the loader reaches the database)."""
    if not settings.get("PG_APP_PASSWORD", ""):
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def app(settings: dict[str, str]) -> Iterator[Conn]:
    """ct_app without any SET ROLE."""
    if not settings.get("PG_APP_PASSWORD", ""):
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn = connect_app(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _rows(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(row) for row in cursor.fetchall()]


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    rows = _rows(conn, sql, params)
    assert len(rows) == 1
    return rows[0][0]


def _denied(conn: Conn, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql)


def test_stg_tables_exist(transaction: Conn) -> None:
    for table, (columns, constraints) in EXPECTED_TABLES.items():
        schema, name = table.split(".")
        found = _rows(
            transaction,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (schema, name),
        )
        assert tuple(str(row[0]) for row in found) == columns, table
        named = _rows(
            transaction,
            "SELECT conname FROM pg_constraint WHERE conrelid = %s::regclass",
            (table,),
        )
        assert sorted(str(row[0]) for row in named) == sorted(constraints), table


def test_migration_idempotent(transaction: Conn, repo_root: Path) -> None:
    sql = (repo_root / "infra" / "postgres" / "migrations" / "0007_stg_bpi.sql").read_text(
        encoding="utf-8"
    )
    transaction.execute(sql)
    transaction.execute(sql)


def test_ct_loader_role_flags(transaction: Conn) -> None:
    flags = _rows(
        transaction,
        "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
        "FROM pg_roles WHERE rolname = 'ct_loader'",
    )
    assert flags == [(False, False, False, False, False)]
    membership = _rows(
        transaction,
        "SELECT m.inherit_option, m.set_option FROM pg_auth_members AS m "
        "JOIN pg_roles AS r ON r.oid = m.roleid JOIN pg_roles AS u ON u.oid = m.member "
        "WHERE r.rolname = 'ct_loader' AND u.rolname = 'ct_app'",
    )
    assert membership == [(False, True)]


def test_ct_loader_cannot_delete_ont(loader: Conn) -> None:
    assert _one(loader, "SELECT current_user") == "ct_loader"
    _denied(loader, "DELETE FROM ont.supplier WHERE false")
    _denied(loader, "TRUNCATE ont.supplier")


def test_ct_loader_cannot_write_property(loader: Conn) -> None:
    _denied(loader, "UPDATE ont.property SET provenance_class = provenance_class WHERE false")


def test_ct_loader_reads_the_manifest(loader: Conn) -> None:
    assert isinstance(_one(loader, "SELECT count(*) FROM raw.manifest"), int)


def test_ct_reader_cannot_read_bpi_event(transaction: Conn) -> None:
    transaction.execute("SET ROLE ct_reader")
    _denied(transaction, "SELECT count(*) FROM stg.bpi_event")


def test_ct_app_without_set_role_cannot_write_stg_bpi(app: Conn) -> None:
    assert _one(app, "SELECT current_user") == "ct_app"
    _denied(
        app,
        "INSERT INTO stg.bpi_case (case_id, purchasing_document, item, company, vendor, attrs, "
        "_load_id, _loaded_at, _row_hash) VALUES ('x', 'x', 'x', 'x', 'x', '{}', 'x', now(), "
        + "'"
        + "0" * 64
        + "')",
    )


@pytest.mark.parametrize("licence", [None, "", "unknown"])
def test_land_file_requires_licence(loader: Conn, licence: str | None) -> None:
    with pytest.raises(psycopg.errors.RaiseException, match="licence"), loader.transaction():
        loader.execute(
            "SELECT raw.land_file(%s, %s, %s, %s, NULL, NULL, now(), %s, %s, %s, %s::text[])",
            (
                "bpi2019",
                "data/raw/bpi2019/BPI_Challenge_2019.xes",
                "0" * 64,
                "application/xml",
                "land-probe",
                "file:data/raw/bpi2019/BPI_Challenge_2019.xes",
                licence,
                ["group:process"],
            ),
        )


def test_land_file_is_definer_owned_by_ct_writer(transaction: Conn) -> None:
    rows = _rows(
        transaction,
        "SELECT r.rolname, p.prosecdef FROM pg_proc AS p "
        "JOIN pg_roles AS r ON r.oid = p.proowner "
        "WHERE p.proname = 'land_file' AND p.pronamespace = 'raw'::regnamespace",
    )
    assert rows == [("ct_writer", True)]


@pytest.mark.parametrize("natural", NATURALS)
def test_ct_key_matches_make_key(loader: Conn, natural: str) -> None:
    assert len(NATURALS) == 20
    assert _one(loader, "SELECT stg.ct_key(%s, %s, %s)", ("po", "bpi", natural)) == make_key(
        "po", "bpi", natural
    )
