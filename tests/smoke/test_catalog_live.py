"""Live provenance catalog check (Phase 0, task 0.7; DESIGN.md section 4).

Needs `make up` and `make db-migrate` first. Every column of every table in schema `ont`
(except the catalog itself) must have one row in `ont.property`, and every catalog row must
use one of the five provenance classes.
"""

from __future__ import annotations

import psycopg

from ct_dataplane.catalog import PROVENANCE_CLASSES, missing_catalog_rows

CATALOG_TABLE = "property"


def _connect(settings: dict[str, str]) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host=settings.get("PG_HOST", "localhost"),
        port=int(settings.get("PG_PORT", "5432")),
        dbname=settings["PG_DB"],
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
        connect_timeout=10,
    )


def _ont_columns_and_catalog(
    cur: psycopg.Cursor[tuple[object, ...]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    cur.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'ont' AND table_name <> %s",
        (CATALOG_TABLE,),
    )
    columns = [(str(obj), str(name)) for obj, name in cur.fetchall()]
    cur.execute("SELECT object_type, name FROM ont.property")
    catalog = [(str(obj), str(name)) for obj, name in cur.fetchall()]
    return columns, catalog


def test_ont_property_catalog_table_exists(settings: dict[str, str]) -> None:
    with _connect(settings) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'ont' AND table_name = %s",
            (CATALOG_TABLE,),
        )
        assert cur.fetchone() is not None, "ont.property is missing: run make db-migrate"


def test_every_ont_column_has_a_catalog_row(settings: dict[str, str]) -> None:
    with _connect(settings) as conn, conn.cursor() as cur:
        columns, catalog = _ont_columns_and_catalog(cur)

    missing = missing_catalog_rows(columns, catalog)
    assert not missing, f"ont columns without an ont.property row: {missing}"


def test_a_new_ont_column_without_a_catalog_row_is_reported(settings: dict[str, str]) -> None:
    """Negative check: an uncatalogued column must be reported by the live query.

    The probe table exists only inside this transaction, and the rollback removes it, so the
    schema is unchanged after the test.
    """
    conn = _connect(settings)
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE ont._probe (x text)")
            columns, catalog = _ont_columns_and_catalog(cur)
        missing = missing_catalog_rows(columns, catalog)
    finally:
        conn.rollback()
        conn.close()
    assert ("_probe", "x") in missing, "the probe column without a catalog row was not reported"


def test_catalog_rows_use_only_the_five_provenance_classes(settings: dict[str, str]) -> None:
    with _connect(settings) as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT provenance_class FROM ont.property")
        used = {str(row[0]) for row in cur.fetchall()}

    unknown = used - PROVENANCE_CLASSES
    assert not unknown, f"unknown provenance classes: {sorted(unknown)}"
