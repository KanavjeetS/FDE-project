"""Live check of migration 0010 (Phase 3, task 3.9): price columns, stg.syn_run, catalog and steps.

`make db-migrate` applies 0010 with every other file. These tests apply the file again, inside a
transaction that is rolled back, so the database keeps no change. The owner login is used for the
DDL; ct_loader is reached with SET ROLE for the grant check. Needs `make up-core` and
`make db-migrate`.
"""

from __future__ import annotations

import re
from pathlib import Path

import psycopg
import psycopg.errors
import pytest

Conn = psycopg.Connection[tuple[object, ...]]

EXPECTED_STEPS = {
    "land",
    "stage_xes",
    "stage_ocel",
    "dq_bpi",
    "sim_p2p",
    "build_ont",
    "crosscheck",
    "synth",
    "sample",
    "project",
    "snapshot",
    "remove_fixture",
}

# (object_type, name, datatype, provenance_class, source_system, transform_ref), spec §2.1.
EXPECTED_CATALOG: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("process_event", "price_before_eur", "Float", "synthetic", "bpi", "ct_loader.synth.prices"),
    ("process_event", "price_after_eur", "Float", "synthetic", "bpi", "ct_loader.synth.prices"),
    (
        "purchase_order",
        "approved_by_id",
        "link:ApprovedBy",
        "assigned_for_teaching",
        "bpi",
        "ct_loader.synth.authority",
    ),
    ("supplier", "payment_terms", "String", "synthetic", "bpi", "ct_loader.synth.terms"),
    ("invoice", "due_date", "Date", "derived", "bpi", "ct_loader.synth.terms"),
    ("legal_entity", "lei", "String", "synthetic", "synthetic", "ct_loader.synth.lei"),
    ("legal_entity", "legal_name", "String", "synthetic", "synthetic", "ct_loader.synth.lei"),
    ("legal_entity", "status", "enum:LeiStatus", "synthetic", "synthetic", "ct_loader.synth.lei"),
    ("legal_entity", "jurisdiction", "String", "synthetic", "synthetic", "ct_loader.synth.lei"),
    (
        "legal_entity",
        "reporting_exceptions",
        "String",
        "synthetic",
        "synthetic",
        "ct_loader.synth.lei",
    ),
    (
        "legal_entity",
        "parent_id",
        "link:ChildOf",
        "assigned_for_teaching",
        "synthetic",
        "ct_loader.synth.lei",
    ),
    ("email", "message_id", "String", "synthetic", "synthetic", "ct_loader.synth.email"),
    ("email", "subject", "String", "synthetic", "synthetic", "ct_loader.synth.email"),
    ("email", "sent_at", "DateTime", "synthetic", "synthetic", "ct_loader.synth.email"),
    (
        "email",
        "direction",
        "enum:EmailDirection",
        "synthetic",
        "synthetic",
        "ct_loader.synth.email",
    ),
    ("email", "status", "enum:EmailStatus", "synthetic", "synthetic", "ct_loader.synth.email"),
    (
        "email",
        "supplier_id",
        "link:Concerns",
        "assigned_for_teaching",
        "synthetic",
        "ct_loader.synth.email",
    ),
)

RUN_COLUMNS = (
    "load_id",
    "generator",
    "version",
    "seed_fingerprint",
    "params",
    "rows_out",
    "output_sha256",
    "counts",
    "finished_at",
)


def _migration(repo_root: Path) -> str:
    return (repo_root / "infra" / "postgres" / "migrations" / "0010_synth.sql").read_text(
        encoding="utf-8"
    )


def _rows(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    return [tuple(row) for row in conn.execute(sql, params).fetchall()]


def _insert_run(conn: Conn, *, load_id: str, fingerprint: str, sha: str) -> None:
    conn.execute(
        "INSERT INTO stg.syn_run (load_id, generator, version, seed_fingerprint, params, "
        "rows_out, output_sha256, counts, finished_at) "
        "VALUES (%s, 'qty_price', '1', %s, '{}'::jsonb, 0, %s, '{}'::jsonb, now())",
        (load_id, fingerprint, sha),
    )


def test_migration_is_idempotent(transaction: Conn, repo_root: Path) -> None:
    sql = _migration(repo_root)
    transaction.execute(sql)
    transaction.execute(sql)


def test_price_columns_are_numeric_18_2_on_process_event(transaction: Conn) -> None:
    rows = _rows(
        transaction,
        "SELECT column_name, data_type, numeric_precision, numeric_scale "
        "FROM information_schema.columns "
        "WHERE table_schema = 'ont' AND table_name = 'process_event' "
        "AND column_name IN ('price_before_eur', 'price_after_eur') ORDER BY column_name",
    )
    assert rows == [
        ("price_after_eur", "numeric", 18, 2),
        ("price_before_eur", "numeric", 18, 2),
    ]


def test_syn_run_has_its_columns_and_checks(transaction: Conn) -> None:
    columns = _rows(
        transaction,
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'stg' AND table_name = 'syn_run'",
    )
    assert sorted(str(row[0]) for row in columns) == sorted(RUN_COLUMNS)
    constraints = _rows(
        transaction,
        "SELECT conname FROM pg_constraint WHERE conrelid = 'stg.syn_run'::regclass",
    )
    assert sorted(str(row[0]) for row in constraints) == sorted(
        ["syn_run_pkey", "syn_run_fp_check", "syn_run_sha_check"]
    )


def test_syn_run_grants_go_to_ct_loader_only(transaction: Conn) -> None:
    public = _rows(
        transaction,
        "SELECT count(*) FROM pg_class AS c, aclexplode(c.relacl) AS a "
        "WHERE c.oid = 'stg.syn_run'::regclass AND a.grantee = 0",
    )
    assert public == [(0,)]
    flags = _rows(
        transaction,
        "SELECT has_table_privilege('ct_loader', 'stg.syn_run', 'SELECT'), "
        "has_table_privilege('ct_loader', 'stg.syn_run', 'INSERT'), "
        "has_table_privilege('ct_loader', 'stg.syn_run', 'UPDATE'), "
        "has_table_privilege('ct_loader', 'stg.syn_run', 'DELETE')",
    )
    assert flags == [(True, True, True, False)]


def test_ct_loader_insert_is_checked_and_delete_is_refused(transaction: Conn) -> None:
    transaction.execute("SET ROLE ct_loader")
    _insert_run(transaction, load_id="synth-test-ok", fingerprint="0" * 16, sha="a" * 64)
    with pytest.raises(psycopg.errors.CheckViolation), transaction.transaction():
        _insert_run(transaction, load_id="synth-test-bad", fingerprint="XYZ", sha="a" * 64)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), transaction.transaction():
        transaction.execute("DELETE FROM stg.syn_run WHERE load_id = 'synth-test-ok'")


def test_load_run_step_list_is_the_twelve_spec_steps(transaction: Conn) -> None:
    definition = _rows(
        transaction,
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conname = 'load_run_step_check' AND conrelid = 'ops.load_run'::regclass",
    )
    assert len(definition) == 1
    steps = set(re.findall(r"'([a-z0-9_]+)'::text", str(definition[0][0])))
    assert steps == EXPECTED_STEPS


def test_catalog_rows_have_the_spec_classes(transaction: Conn) -> None:
    for object_type, name, datatype, klass, source, transform in EXPECTED_CATALOG:
        rows = _rows(
            transaction,
            "SELECT datatype, provenance_class, source_system, transform_ref "
            "FROM ont.property WHERE object_type = %s AND name = %s",
            (object_type, name),
        )
        assert rows == [(datatype, klass, source, transform)], f"{object_type}.{name}"
