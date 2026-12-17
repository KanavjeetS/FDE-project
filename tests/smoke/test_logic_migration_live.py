"""Live check of migration 0011 (Phase 4, task 4.2) on the scratch database.

Spec: docs/phases/PHASE_4_PLAN.md section 7.1 (4.2). Written first, red until 0011_logic.sql exists.

Runs only against ct_logic_scratch (created from ct_logic_scratch_tpl, dropped after). Never the dev
database. Talks to Postgres through `docker compose exec postgres psql` as the container's owner
login, so no password is read or printed. Run with CT_LOGIC_SCRATCH=1.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(os.environ.get("CT_REPO", "/home/itkanavjeet/src/FDE-project"))
MIGRATION = REPO / "infra/postgres/migrations/0011_logic.sql"
SCRATCH = "ct_logic_scratch"
TEMPLATE = "ct_logic_scratch_tpl"
pytestmark = pytest.mark.skipif(
    os.environ.get("CT_LOGIC_SCRATCH") != "1",
    reason="set CT_LOGIC_SCRATCH=1 and run infra/scripts/scratch_logic_db.sh create",
)
SIX_TABLES = (
    "feat.build",
    "feat.item_facts",
    "feat.supplier_risk",
    "feat.conformance_violation",
    "feat.lead_time_pred",
    "ops.exception_detail",
)

pytestmark = pytest.mark.skipif(
    os.environ.get("CT_LOGIC_SCRATCH") != "1", reason="set CT_LOGIC_SCRATCH=1 (scratch database)"
)


def compose(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    cmd = [
        "env",
        "-u",
        "OPENFGA_STORE_ID",
        "docker",
        "compose",
        "--env-file",
        ".env",
        "-f",
        "infra/docker-compose.yml",
        "--profile",
        "core",
        "exec",
        "-T",
        "postgres",
        "sh",
        "-c",
        'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -',
        "sh",
        *args,
    ]
    return subprocess.run(  # noqa: S603 - fixed argv; test only
        cmd, cwd=REPO, input=stdin, capture_output=True, text=True, check=False
    )


def sql(db: str, text: str) -> str:
    done = compose(db, stdin=text)
    assert done.returncode == 0, done.stderr
    return done.stdout


def query(db: str, text: str) -> list[list[str]]:
    """Rows of a query, '|' separated, tuples only (-At)."""
    cmd_text = f"\\pset format unaligned\n\\pset fieldsep |\n\\pset tuples_only on\n{text};\n"
    out = sql(db, cmd_text)
    return [line.split("|") for line in out.splitlines() if line.strip()]


def drop_scratch() -> None:
    compose("postgres", stdin=f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n")


@pytest.fixture(scope="module")
def scratch() -> Iterator[str]:
    drop_scratch()
    sql("postgres", f"CREATE DATABASE {SCRATCH} TEMPLATE {TEMPLATE};\n")
    sql(
        SCRATCH,
        f"GRANT CONNECT ON DATABASE {SCRATCH} TO ct_app;\n",
    )
    try:
        yield SCRATCH
    finally:
        drop_scratch()


def test_migration_applies_twice_in_one_transaction(scratch: str) -> None:
    body = MIGRATION.read_text(encoding="utf-8")
    sql(scratch, "BEGIN;\n" + body + "\n" + body + "\nROLLBACK;\n")


def test_ct_logic_role_flags(scratch: str) -> None:
    rows = query(
        scratch,
        "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname = 'ct_logic'",
    )
    assert rows == [["f", "f", "f", "f", "f", "f"]]


def test_ct_app_membership_options(scratch: str) -> None:
    rows = query(
        scratch,
        "SELECT m.inherit_option, m.set_option FROM pg_auth_members m "
        "JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member "
        "WHERE r.rolname = 'ct_logic' AND u.rolname = 'ct_app'",
    )
    assert rows == [["f", "t"]]


def _as_logic(body: str) -> str:
    """Run `body` as ct_logic; each probe prints CHECK name=result as a NOTICE."""
    return (
        "DO $$ BEGIN EXECUTE 'SET ROLE ct_logic'; END $$;\n"
        + body
        + "\nDO $$ BEGIN EXECUTE 'RESET ROLE'; END $$;\n"
    )


def _probe(name: str, statement: str) -> str:
    return (
        "DO $$ DECLARE r text := 'ok'; BEGIN\n"
        f"  BEGIN {statement};\n"
        "  EXCEPTION WHEN insufficient_privilege THEN r := 'insufficient'; END;\n"
        f"  RAISE NOTICE 'CHECK {name}=%', r;\n"
        "END $$;\n"
    )


def test_ct_logic_privileges(scratch: str) -> None:
    body = "".join(
        [
            _probe("delete_invoice", "DELETE FROM ont.invoice WHERE false"),
            _probe("update_supplier_name", "UPDATE ont.supplier SET name = name WHERE false"),
            _probe(
                "update_supplier_risk",
                "UPDATE ont.supplier SET risk_score = risk_score WHERE false",
            ),
            _probe(
                "update_exception_event",
                "UPDATE ops.exception_event SET kind = kind WHERE false",
            ),
            _probe("delete_exception_event", "DELETE FROM ops.exception_event WHERE false"),
            _probe(
                "insert_exception", "INSERT INTO ont.exception SELECT * FROM ont.exception LIMIT 0"
            ),
        ]
    )
    out = compose(scratch, stdin=_as_logic(body)).stderr
    checks = dict(re.findall(r"CHECK (\w+)=(\w+)", out))
    assert checks == {
        "delete_invoice": "insufficient",
        "update_supplier_name": "insufficient",
        "update_supplier_risk": "ok",
        "update_exception_event": "insufficient",
        "delete_exception_event": "insufficient",
        "insert_exception": "ok",
    }, out


def test_ct_logic_cannot_read_trainer(scratch: str) -> None:
    exists = query(scratch, "SELECT count(*) FROM pg_namespace WHERE nspname = 'trainer'")
    if exists == [["0"]]:
        pytest.skip("schema trainer is absent")
    body = _probe("read_planted_value", "PERFORM 1 FROM trainer.planted_value LIMIT 1")
    out = compose(scratch, stdin=_as_logic(body)).stderr
    assert re.findall(r"CHECK read_planted_value=(\w+)", out) == ["insufficient"], out


def test_every_column_of_six_tables_is_catalogued_once_as_derived(scratch: str) -> None:
    listed = ", ".join(f"'{t}'" for t in SIX_TABLES)
    rows = query(
        scratch,
        "SELECT c.relnamespace::regnamespace::text || '.' || c.relname, a.attname, "  # noqa: S608
        "coalesce(p.n, 0), coalesce(p.cls, '') FROM pg_class c "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "LEFT JOIN (SELECT table_name, column_name, count(*) AS n, min(provenance_class) AS cls "
        "FROM feat.property GROUP BY table_name, column_name) p "
        "ON p.table_name = c.relnamespace::regnamespace::text || '.' || c.relname "
        "AND p.column_name = a.attname "
        f"WHERE (c.relnamespace::regnamespace::text || '.' || c.relname) IN ({listed}) "
        "ORDER BY 1, 2",
    )
    assert rows, "no columns found for the six tables"
    bad = [r for r in rows if r[2] != "1" or r[3] != "derived"]
    assert bad == [], bad


def test_inbox_view_owned_by_ct_logic(scratch: str) -> None:
    rows = query(
        scratch,
        "SELECT matviewowner FROM pg_matviews "
        "WHERE schemaname = 'ops' AND matviewname = 'inbox_po'",
    )
    assert rows == [["ct_logic"]]
