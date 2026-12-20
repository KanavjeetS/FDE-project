"""Migration 0015 (Phase 7, task 7.1): the assistant's read-only role, its log role and the run
store (PHASE_7_PLAN D5, D13).

The static checks read the file and run everywhere. The live checks run only against
ct_assistant_scratch: set CT_ASSISTANT_SCRATCH=1 with the PG_* values in the environment and the
stack up. The scratch database is built from the init script and every migration in name order,
each probe runs inside BEGIN ... ROLLBACK, and the scratch database is dropped afterwards. The dev
database is never named.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "infra/postgres/migrations"
MIGRATION = MIGRATIONS / "0015_assistant.sql"
INIT = REPO / "infra/postgres/init/001_schemas.sql"

SCRATCH: Final = "ct_assistant_scratch"
TOOL: Final = "ct_assistant"
LOG: Final = "ct_assistant_log"
ENABLED: Final = os.environ.get("CT_ASSISTANT_SCRATCH") == "1"
SKIP_REASON: Final = (
    "live test: set CT_ASSISTANT_SCRATCH=1 and the PG_* values in the environment, stack up"
)
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
RESULT = re.compile(r"RESULT=(allowed|insufficient|refused)")

SEED_RUN: Final = """
INSERT INTO ops.assistant_run (run_id, case_ref, provider, model, prompt_sha256, input, output,
                               validation, status, tokens_in, tokens_out, cost_usd, latency_ms)
VALUES ('asst-test1', 'case-test1', 'fake', 'model-test', repeat('a', 64), '{}'::jsonb, NULL,
        NULL, 'PROPOSED', 0, 0, 0, 0);
"""
SEED_FEEDBACK_EDIT: Final = """
INSERT INTO ops.assistant_feedback (run_id, person, verdict, diff, note)
VALUES ('asst-test1', 'ana.clerk', 'edit', '--- a' || chr(10) || '+++ b', NULL);
"""

# Statements the tool role must be refused (insufficient privilege), one per table or schema.
TOOL_REFUSED: Final = {
    "insert_invoice": "INSERT INTO ont.invoice (id) VALUES ('inv.ct.test1')",
    "update_supplier": "UPDATE ont.supplier SET name = name WHERE false",
    "delete_invoice": "DELETE FROM ont.invoice WHERE false",
    "truncate_invoice": "TRUNCATE ont.invoice",
    "read_run_store": "SELECT count(*) FROM ops.assistant_run",
    "write_exception_detail": "UPDATE ops.exception_detail SET rule_id = rule_id WHERE false",
}

UPDATE_MODEL: Final = "UPDATE ops.assistant_run SET model = 'other' WHERE run_id = 'asst-test1'"
UPDATE_STATUS: Final = (
    "UPDATE ops.assistant_run SET status = 'APPROVED' WHERE run_id = 'asst-test1'"
)
DELETE_RUN: Final = "DELETE FROM ops.assistant_run WHERE run_id = 'asst-test1'"


def psql(script: str, db: str = SCRATCH) -> subprocess.CompletedProcess[str]:
    """Run SQL in the postgres container as the owner login. `db` is the scratch or postgres."""
    assert db in ("postgres", SCRATCH), db
    return subprocess.run(  # noqa: S603 - fixed argv; the database name is checked above
        [  # noqa: S607 - docker and env come from PATH, as in actions/tests/scratch.py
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
            'psql -X -q -A -t -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -',
            "sh",
            db,
        ],
        cwd=REPO,
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )


def run_ok(script: str, db: str = SCRATCH) -> list[str]:
    done = psql(script, db)
    assert done.returncode == 0, done.stderr[-400:]
    return [line for line in done.stdout.splitlines() if line.strip()]


def probe(statement: str, *, role: str | None = None, extra: str = "") -> str:
    """Run one statement as `role` (or the owner); return allowed, insufficient or refused.

    insufficient: the grants denied it. refused: a trigger raised. `extra` runs first, as the
    owner, in the same rolled-back transaction. Any other error fails the test.
    """
    set_role = f"SET ROLE {role};\n" if role else ""
    reset_role = "RESET ROLE;\n" if role else ""
    script = (
        "BEGIN;\n"
        + extra
        + set_role
        + "DO $$ BEGIN\n"
        + "  BEGIN\n"
        + f"    {statement};\n"
        + "    RAISE NOTICE 'RESULT=allowed';\n"
        + "  EXCEPTION\n"
        + "    WHEN insufficient_privilege THEN RAISE NOTICE 'RESULT=insufficient';\n"
        + "    WHEN raise_exception THEN RAISE NOTICE 'RESULT=refused';\n"
        + "  END;\n"
        + "END $$;\n"
        + reset_role
        + "ROLLBACK;\n"
    )
    done = psql(script)
    assert done.returncode == 0, done.stderr[-400:]
    found: list[str] = RESULT.findall(done.stderr)
    assert len(found) == 1, done.stderr[-400:]
    return found[0]


def migration_text() -> str:
    return MIGRATION.read_text(encoding="utf-8")


def _statements(text: str) -> list[str]:
    return [" ".join(part.split()) for part in text.split(";")]


# 1. Static: the file says what the plan says (no database needed) --------------------------------


def test_the_migration_file_exists() -> None:
    assert MIGRATION.exists(), "0015_assistant.sql is written"


def test_both_roles_are_nologin_members_of_ct_app_with_set_only() -> None:
    text = migration_text()
    assert "rolname = 'ct_assistant'" in text
    assert "rolname = 'ct_assistant_log'" in text
    assert "ALTER ROLE ct_assistant NOLOGIN" in text
    assert "ALTER ROLE ct_assistant_log NOLOGIN" in text
    assert "GRANT ct_assistant TO ct_app WITH INHERIT FALSE, SET TRUE" in text
    assert "GRANT ct_assistant_log TO ct_app WITH INHERIT FALSE, SET TRUE" in text


def test_the_tool_role_is_granted_reads_only() -> None:
    grants = [s for s in _statements(migration_text()) if s.startswith("GRANT")]
    to_tool = [s for s in grants if s.endswith("TO ct_assistant")]
    assert to_tool, "the tool role has grants"
    for statement in to_tool:
        privileges = statement.split(" ON ")[0]
        for write in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert write not in privileges, statement
    # Every grant to the tool role names only the three schemas it reads (ont, feat, ops).
    assert all(re.search(r"\b(ont|feat|ops)\b", s.split(" TO ")[0]) for s in to_tool)


def test_the_tool_role_reads_the_tables_plan_d5_names() -> None:
    text = " ".join(migration_text().split())
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_assistant" in text
    assert "GRANT SELECT ON ops.exception_detail, ops.clock, feat.supplier_risk" in text
    assert "TO ct_assistant;" in text


def test_the_run_store_tables_carry_their_keys_and_checks() -> None:
    text = " ".join(migration_text().split())
    assert "CREATE TABLE IF NOT EXISTS ops.assistant_run" in text
    assert "CREATE TABLE IF NOT EXISTS ops.assistant_feedback" in text
    assert "PRIMARY KEY (run_id)" in text
    assert "REFERENCES ont.exception (id)" in text
    assert "'PROPOSED', 'BLOCKED', 'APPROVED', 'EDITED', 'REJECTED'" in text
    assert "prompt_sha256 text NOT NULL" in text
    assert "REFERENCES ops.assistant_run (run_id)" in text
    assert "'approve', 'edit', 'reject'" in text
    assert "assistant_feedback_diff_check" in text


def test_the_log_role_may_update_only_the_status_of_a_run() -> None:
    text = " ".join(migration_text().split())
    assert "GRANT UPDATE (status) ON ops.assistant_run TO ct_assistant_log" in text
    assert "GRANT UPDATE ON ops.assistant_run" not in text


def test_the_run_store_is_append_only_by_trigger_except_status() -> None:
    text = " ".join(migration_text().split())
    for table in ("ops.assistant_run", "ops.assistant_feedback"):
        assert f"ON {table}" in text, table
    assert text.count("ops.refuse_audit_change()") >= 4
    assert "ops.assistant_run_guard()" in text


# 2. Live: the database enforces it ----------------------------------------------------------


@pytest.fixture(scope="module")
def scratch() -> Iterator[str]:
    """Build ct_assistant_scratch from the init script and all migrations, drop it afterwards."""
    drop = f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n"
    done = psql(drop, db="postgres")
    assert done.returncode == 0, done.stderr[-400:]
    done = psql(f"CREATE DATABASE {SCRATCH};\n", db="postgres")
    assert done.returncode == 0, done.stderr[-400:]
    # Up to and including this migration: later files may be unfinished and are not this test's.
    upto = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name <= MIGRATION.name]
    build = INIT.read_text(encoding="utf-8") + "\n"
    build += "".join(path.read_text(encoding="utf-8") + "\n" for path in upto)
    try:
        done = psql("BEGIN;\n" + build + "\nCOMMIT;\n")
        assert done.returncode == 0, done.stderr[-400:]
        yield SCRATCH
    finally:
        psql(drop, db="postgres")


@LIVE
def test_both_roles_are_nologin_with_no_extra_power(scratch: str) -> None:
    flags = run_ok(
        "SELECT string_agg(concat_ws('|', rolname, rolcanlogin, rolsuper, rolcreatedb,"
        " rolcreaterole, rolreplication, rolbypassrls), ';' ORDER BY rolname)"
        " FROM pg_roles WHERE rolname IN ('ct_assistant', 'ct_assistant_log');\n",
        scratch,
    )
    assert flags == ["ct_assistant|f|f|f|f|f|f;ct_assistant_log|f|f|f|f|f|f"]
    membership = run_ok(
        "SELECT string_agg(r.rolname || '|' || m.inherit_option || '|' || m.set_option, ';'"
        " ORDER BY r.rolname) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
        " JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = 'ct_app'"
        " AND r.rolname IN ('ct_assistant', 'ct_assistant_log');\n",
        scratch,
    )
    assert membership == ["ct_assistant|false|true;ct_assistant_log|false|true"]


@LIVE
@pytest.mark.parametrize(
    "table",
    ["ont.invoice", "ont.property", "ops.exception_detail", "ops.clock", "feat.supplier_risk"],
)
def test_the_tool_role_reads_the_tables_it_needs(scratch: str, table: str) -> None:
    sql = f"SELECT has_table_privilege('{TOOL}', '{table}', 'SELECT');"
    assert run_ok(sql, scratch) == ["t"], table


@LIVE
@pytest.mark.parametrize("name", sorted(TOOL_REFUSED))
def test_the_tool_role_is_refused_every_write_and_the_run_store(scratch: str, name: str) -> None:
    assert probe(TOOL_REFUSED[name], role=TOOL) == "insufficient", name


@LIVE
def test_the_tool_role_has_no_privilege_outside_its_three_schemas(scratch: str) -> None:
    # Every schema but the three the tools read (and public, which grants USAGE to everyone by
    # default) must refuse the tool role: no usage, and no table privilege of any kind.
    query = """
SELECT concat_ws('|',
  (SELECT count(*) FROM pg_namespace
    WHERE nspname NOT IN ('ont', 'feat', 'ops', 'public', 'information_schema')
      AND left(nspname, 3) <> 'pg_'
      AND has_schema_privilege('ct_assistant', nspname, 'USAGE')),
  (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname NOT IN ('ont', 'feat', 'ops', 'information_schema')
      AND left(n.nspname, 3) <> 'pg_' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND (has_table_privilege('ct_assistant', c.oid, 'SELECT')
        OR has_table_privilege('ct_assistant', c.oid, 'INSERT')
        OR has_table_privilege('ct_assistant', c.oid, 'UPDATE')
        OR has_table_privilege('ct_assistant', c.oid, 'DELETE')
        OR has_table_privilege('ct_assistant', c.oid, 'TRUNCATE'))));
"""
    assert run_ok(query, scratch) == ["0|0"]


@LIVE
def test_the_tool_role_is_refused_a_read_of_a_table_outside_its_schemas(scratch: str) -> None:
    listing = (
        "SELECT n.nspname || '.' || c.relname FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relkind = 'r' AND left(n.nspname, 3) <> 'pg_'"
        " AND n.nspname NOT IN ('ont', 'feat', 'ops', 'public', 'information_schema')"
        " ORDER BY 1 LIMIT 1;\n"
    )
    found = run_ok(listing, scratch)
    assert found, "the scratch database has at least one table outside the tool's schemas"
    # The name comes from the catalogue just above, never from input.
    sql = f"SELECT count(*) FROM {found[0]}"  # noqa: S608
    assert probe(sql, role=TOOL) == "insufficient"


@LIVE
def test_the_log_role_inserts_and_reads_the_run_store_and_changes_only_status(
    scratch: str,
) -> None:
    expected = {
        ("ops.assistant_run", "INSERT"): "t",
        ("ops.assistant_run", "SELECT"): "t",
        ("ops.assistant_run", "DELETE"): "f",
        ("ops.assistant_run", "TRUNCATE"): "f",
        ("ops.assistant_feedback", "INSERT"): "t",
        ("ops.assistant_feedback", "SELECT"): "t",
        ("ops.assistant_feedback", "UPDATE"): "f",
        ("ops.assistant_feedback", "DELETE"): "f",
    }
    for (table, privilege), value in expected.items():
        sql = f"SELECT has_table_privilege('{LOG}', '{table}', '{privilege}');"
        assert run_ok(sql, scratch) == [value], (table, privilege)
    columns = (
        "SELECT concat_ws('|',"
        f" has_column_privilege('{LOG}', 'ops.assistant_run', 'status', 'UPDATE'),"
        f" has_column_privilege('{LOG}', 'ops.assistant_run', 'model', 'UPDATE'),"
        f" has_table_privilege('{LOG}', 'ont.invoice', 'SELECT'));"
    )
    assert run_ok(columns, scratch) == ["t|f|f"]


@LIVE
def test_the_log_role_may_change_a_run_status_but_nothing_else(scratch: str) -> None:
    assert probe(UPDATE_STATUS, role=LOG, extra=SEED_RUN) == "allowed"
    assert probe(UPDATE_MODEL, role=LOG, extra=SEED_RUN) == "insufficient"
    assert probe(DELETE_RUN, role=LOG, extra=SEED_RUN) == "insufficient"


@LIVE
def test_a_decided_run_is_final_even_for_the_owner(scratch: str) -> None:
    decided = SEED_RUN + UPDATE_STATUS + ";\n"
    assert (
        probe(
            "UPDATE ops.assistant_run SET status = 'EDITED' WHERE run_id = 'asst-test1'",
            extra=decided,
        )
        == "refused"
    )


@LIVE
def test_the_owner_cannot_change_the_run_except_its_status(scratch: str) -> None:
    assert probe(UPDATE_MODEL, extra=SEED_RUN) == "refused"
    assert probe(DELETE_RUN, extra=SEED_RUN) == "refused"


@LIVE
def test_the_run_store_refuses_truncate_for_the_owner(scratch: str) -> None:
    assert probe("TRUNCATE ops.assistant_feedback") == "refused"


@LIVE
def test_feedback_is_append_only_for_the_log_role(scratch: str) -> None:
    assert (
        probe(
            "UPDATE ops.assistant_feedback SET note = 'x'",
            role=LOG,
            extra=SEED_RUN + SEED_FEEDBACK_EDIT,
        )
        == "insufficient"
    )
    assert (
        probe(
            "INSERT INTO ops.assistant_feedback (run_id, person, verdict, note)"
            " VALUES ('asst-test1', 'ana.clerk', 'reject', 'wrong subject')",
            role=LOG,
            extra=SEED_RUN,
        )
        == "allowed"
    )


@LIVE
def test_an_edit_needs_a_diff(scratch: str) -> None:
    bad = (
        "INSERT INTO ops.assistant_feedback (run_id, person, verdict)"
        " VALUES ('asst-test1', 'ana.clerk', 'edit');"
    )
    done = psql("BEGIN;\n" + SEED_RUN + "SET ROLE ct_assistant_log;\n" + bad + "\nROLLBACK;\n")
    assert done.returncode != 0
    assert "assistant_feedback_diff_check" in done.stderr


@LIVE
def test_a_second_application_changes_nothing(scratch: str) -> None:
    fingerprint = (
        "SELECT string_agg(concat_ws(' ', table_name, grantee, privilege_type), ',' ORDER BY"
        " table_name, grantee, privilege_type) FROM information_schema.role_table_grants"
        " WHERE table_schema = 'ops' AND table_name IN ('assistant_run', 'assistant_feedback');"
    )
    before = run_ok(fingerprint, scratch)
    done = psql("BEGIN;\n" + migration_text() + "\nCOMMIT;\n", scratch)
    assert done.returncode == 0, done.stderr[-400:]
    assert run_ok(fingerprint, scratch) == before
