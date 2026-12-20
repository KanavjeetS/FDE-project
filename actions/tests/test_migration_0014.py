"""Migration 0014 (Phase 6 workbench): the read-only role ct_web (PHASE_6_PLAN W2), the triage table
ops.exception_triage, and the grants the triage, clock and precheck endpoints need (W4, W5).

The static checks read the file. The live checks run only against ct_actions_scratch (set
CT_ACTIONS_SCRATCH=1 with the PG_* values and the stack up) and never touch the dev database.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from scratch import ENABLED, SKIP_REASON, build_scratch, drop_scratch, psql

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "infra/postgres/migrations/0014_workbench.sql"
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)

# Everything ct_web may read in schema ops (PHASE_6_PLAN W2). ont and feat are read whole.
WEB_OPS_TABLES = (
    "audit_payload",
    "clock",
    "exception_detail",
    "exception_event",
    "exception_triage",
    "inbox_po",
    "logic_run",
    "webhook_request",
)
WEB_AUTHORITY_COLUMNS = ("user_code", "roles", "limit_eur", "enabled")


def _text() -> str:
    assert MIGRATION.exists(), "0014_workbench.sql is written"
    return " ".join(MIGRATION.read_text(encoding="utf-8").split())  # spacing does not matter


# --- static checks ---


def test_the_web_role_is_nologin_and_the_app_login_may_only_set_it() -> None:
    text = _text()
    assert "CREATE ROLE ct_web NOLOGIN" in text
    assert "ALTER ROLE ct_web NOLOGIN" in text
    assert "GRANT ct_web TO ct_app WITH INHERIT FALSE, SET TRUE" in text


def test_the_triage_table_has_its_key_its_foreign_keys_and_the_three_labels() -> None:
    text = _text()
    assert "CREATE TABLE IF NOT EXISTS ops.exception_triage" in text
    assert "PRIMARY KEY (exception_id)" in text
    assert "REFERENCES ont.exception (id)" in text
    assert "REFERENCES ont.action (id)" in text
    assert "'WITHIN_TOLERANCE', 'KNOWN_SUPPLIER_PRACTICE', 'DATA_ERROR'" in text
    for column in (
        "owner",
        "snoozed_until",
        "dismiss_label",
        "note",
        "last_action_id",
        "updated_at",
    ):
        assert re.search(rf"\b{column}\s", text), column


def test_revoke_comes_before_the_grants_so_a_re_run_is_exact() -> None:
    text = _text()
    assert text.index("REVOKE") < text.index("GRANT USAGE ON SCHEMA ont, feat, ops TO ct_web")
    assert text.index("REVOKE ALL ON ALL TABLES IN SCHEMA ont, feat, ops FROM ct_web") < text.index(
        "GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_web"
    )


def test_the_web_role_is_granted_select_only() -> None:
    text = _text()
    grants_to_web = re.findall(r"GRANT ([^;]*?) TO ct_web", text)
    assert grants_to_web, "ct_web is granted something"
    for privileges in grants_to_web:
        assert privileges.strip() == "USAGE ON SCHEMA ont, feat, ops" or privileges.startswith(
            "SELECT"
        ), privileges
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|TRUNCATE)\b", privileges), privileges


def test_the_web_role_gets_nothing_on_trainer_raw_or_stg() -> None:
    text = _text()
    for line in re.findall(r"GRANT [^;]*? TO ct_web", text):
        assert not re.search(r"\b(trainer|raw|stg)\.", line), line


def test_the_web_role_reads_the_authority_by_column_only() -> None:
    text = _text()
    columns = ", ".join(WEB_AUTHORITY_COLUMNS)
    assert f"GRANT SELECT ({columns}) ON ops.action_authority TO ct_web" in text


def test_the_service_role_gets_the_triage_clock_and_status_rights() -> None:
    text = _text()
    assert "GRANT SELECT, INSERT, UPDATE ON ops.exception_triage TO ct_actions" in text
    assert "GRANT UPDATE (status) ON ont.exception TO ct_actions" in text
    assert "GRANT SELECT, UPDATE ON ops.clock TO ct_actions" in text


# --- live checks ---


@pytest.fixture(scope="module")
def scratch() -> object:
    build_scratch()
    try:
        yield None
    finally:
        drop_scratch()


def _query(sql: str) -> str:
    done = psql(sql)
    assert done.returncode == 0, "the probe ran: " + done.stderr[-200:]
    return done.stdout.strip()


@LIVE
def test_the_web_role_can_write_no_table_in_any_schema(scratch: object) -> None:
    sql = (
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname IN ('ont', 'feat', 'ops', 'trainer', 'raw', 'stg')"
        " AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        " AND (has_table_privilege('ct_web', c.oid, 'INSERT')"
        " OR has_table_privilege('ct_web', c.oid, 'UPDATE')"
        " OR has_table_privilege('ct_web', c.oid, 'DELETE')"
        " OR has_table_privilege('ct_web', c.oid, 'TRUNCATE'));"
    )
    assert _query(sql) == "0"


@LIVE
def test_the_web_role_reads_exactly_the_ops_tables_of_the_plan(scratch: object) -> None:
    sql = (
        "SELECT string_agg(n.nspname || '.' || c.relname, ',' ORDER BY n.nspname, c.relname)"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname IN ('ops', 'trainer', 'raw', 'stg') AND c.relkind IN ('r', 'p', 'v', 'm')"
        " AND has_table_privilege('ct_web', c.oid, 'SELECT');"
    )
    expected = ",".join(f"ops.{name}" for name in sorted(WEB_OPS_TABLES))
    assert _query(sql) == expected


@LIVE
def test_the_web_role_reads_every_table_of_ont_and_feat(scratch: object) -> None:
    sql = (
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname IN ('ont', 'feat') AND c.relkind IN ('r', 'p', 'v', 'm')"
        " AND NOT has_table_privilege('ct_web', c.oid, 'SELECT');"
    )
    assert _query(sql) == "0"


@LIVE
def test_the_web_role_reads_the_authority_columns_and_not_the_table(scratch: object) -> None:
    for column in WEB_AUTHORITY_COLUMNS:
        sql = (
            f"SELECT has_column_privilege('ct_web', 'ops.action_authority', '{column}', 'SELECT');"
        )
        assert _query(sql) == "t", column
    assert _query("SELECT has_table_privilege('ct_web', 'ops.action_authority', 'SELECT');") == "f"


@LIVE
def test_the_app_login_sets_the_web_role_without_inheriting_it(scratch: object) -> None:
    assert _query("SELECT pg_has_role('ct_app', 'ct_web', 'SET');") == "t"
    assert _query("SELECT pg_has_role('ct_app', 'ct_web', 'USAGE');") == "f"


@LIVE
def test_the_service_role_inserts_and_updates_the_triage_table_but_never_deletes(
    scratch: object,
) -> None:
    probes = {"SELECT": "t", "INSERT": "t", "UPDATE": "t", "DELETE": "f"}
    for privilege, expected in probes.items():
        sql = f"SELECT has_table_privilege('ct_actions', 'ops.exception_triage', '{privilege}');"
        assert _query(sql) == expected, privilege


@LIVE
def test_the_service_role_changes_only_the_status_of_an_exception(scratch: object) -> None:
    status = "SELECT has_column_privilege('ct_actions', 'ont.exception', 'status', 'UPDATE');"
    rule = "SELECT has_column_privilege('ct_actions', 'ont.exception', 'rule_id', 'UPDATE');"
    assert _query(status) == "t"
    assert _query(rule) == "f"
    assert _query("SELECT has_table_privilege('ct_actions', 'ont.exception', 'UPDATE');") == "f"


@LIVE
def test_the_service_role_updates_the_clock_and_cannot_add_or_remove_it(scratch: object) -> None:
    assert _query("SELECT has_table_privilege('ct_actions', 'ops.clock', 'UPDATE');") == "t"
    assert _query("SELECT has_table_privilege('ct_actions', 'ops.clock', 'INSERT');") == "f"
    assert _query("SELECT has_table_privilege('ct_actions', 'ops.clock', 'DELETE');") == "f"


@LIVE
def test_a_second_application_changes_nothing(scratch: object) -> None:
    # The grants as sets (aclexplode), not as ACL text: a REVOKE and GRANT may reorder the text
    # of an ACL without changing one privilege.
    grantee = "CASE WHEN e.grantee = 0 THEN 'PUBLIC' ELSE e.grantee::regrole::text END"
    snapshot = (
        "SELECT md5(coalesce(string_agg(x, ';' ORDER BY x), ''))"  # noqa: S608 (fixed text)
        " FROM ("
        f" SELECT n.nspname || '.' || c.relname || ' ' || {grantee} || ' ' || e.privilege_type"
        " || ' ' || e.is_grantable::text AS x"
        " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " CROSS JOIN LATERAL aclexplode(c.relacl) e"
        " WHERE n.nspname IN ('ont', 'feat', 'ops')"
        " UNION ALL"
        f" SELECT n.nspname || '.' || c.relname || '.' || a.attname || ' ' || {grantee}"
        " || ' ' || e.privilege_type || ' ' || e.is_grantable::text"
        " FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " CROSS JOIN LATERAL aclexplode(a.attacl) e"
        " WHERE n.nspname IN ('ont', 'feat', 'ops') AND a.attnum > 0"
        " UNION ALL"
        " SELECT rolname || ' ' || rolcanlogin::text FROM pg_roles WHERE rolname LIKE 'ct\\_%'"
        ") s;"
    )
    before = _query(snapshot)
    done = psql("BEGIN;\n" + MIGRATION.read_text(encoding="utf-8") + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr[-200:]
    assert _query(snapshot) == before
