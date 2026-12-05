"""Live checks for the data-plane tables (Phase 1, task 1.2; DESIGN section 5).

Needs `make up` and `make db-migrate`. Each write runs in a transaction that is rolled back, so
the tables are left as they were. The constraints are what the connectors rely on: a manifest
row always has a valid hash, exactly one of payload or blob, and one row per source version.
"""

from __future__ import annotations

import psycopg
import psycopg.errors
import pytest

GOOD_HASH = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
TABLES = [
    ("raw", "manifest"),
    ("raw", "manifest_acl"),
    ("stg", "content"),
    ("ops", "cursor"),
    ("ops", "dead_letter"),
]

MANIFEST_SQL = (
    "INSERT INTO raw.manifest "
    "(source_system, source_uri, content_hash, mime_type, ingested_at, load_id, payload) "
    "VALUES (%s, %s, %s, %s, now(), %s, %s)"
)


def _connect(settings: dict[str, str]) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host=settings.get("PG_HOST", "localhost"),
        port=int(settings.get("PG_PORT", "5432")),
        dbname=settings["PG_DB"],
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
        connect_timeout=10,
    )


def test_dataplane_tables_exist(settings: dict[str, str]) -> None:
    with _connect(settings) as conn, conn.cursor() as cur:
        for schema, table in TABLES:
            cur.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = %s",
                (schema, table),
            )
            assert cur.fetchone() is not None, f"{schema}.{table} is missing: run make db-migrate"


def test_manifest_rejects_a_content_hash_that_is_not_sha256(settings: dict[str, str]) -> None:
    conn = _connect(settings)
    try:
        with pytest.raises(psycopg.errors.CheckViolation), conn.cursor() as cur:
            cur.execute(MANIFEST_SQL, ("s3", "s3://ct-raw/x", "NOT-A-HASH", "text/csv", "l1", "{}"))
    finally:
        conn.rollback()
        conn.close()


def test_manifest_rejects_a_row_with_neither_payload_nor_blob(settings: dict[str, str]) -> None:
    conn = _connect(settings)
    try:
        with pytest.raises(psycopg.errors.CheckViolation), conn.cursor() as cur:
            cur.execute(
                "INSERT INTO raw.manifest "
                "(source_system, source_uri, content_hash, mime_type, ingested_at, load_id) "
                "VALUES ('s3', 's3://ct-raw/y', %s, 'text/csv', now(), 'l1')",
                (GOOD_HASH,),
            )
    finally:
        conn.rollback()
        conn.close()


def test_manifest_keeps_one_row_per_source_version(settings: dict[str, str]) -> None:
    """Re-recording the same content at the same location is a unique violation, not a new row."""
    conn = _connect(settings)
    try:
        with pytest.raises(psycopg.errors.UniqueViolation), conn.cursor() as cur:
            args = ("s3", "s3://ct-raw/z", GOOD_HASH, "text/csv", "l1", "{}")
            cur.execute(MANIFEST_SQL, args)
            cur.execute(MANIFEST_SQL, args)
    finally:
        conn.rollback()
        conn.close()


def test_dead_letter_needs_at_least_one_attempt(settings: dict[str, str]) -> None:
    conn = _connect(settings)
    try:
        with pytest.raises(psycopg.errors.CheckViolation), conn.cursor() as cur:
            cur.execute(
                "INSERT INTO ops.dead_letter (connector, source_uri, load_id, attempts, error) "
                "VALUES ('tabular', 'file:///x.csv', 'l1', 0, 'boom')"
            )
    finally:
        conn.rollback()
        conn.close()
