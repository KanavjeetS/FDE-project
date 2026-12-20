"""Migration 0017 (ADR-25): ct_actions may write ont.invoice (on_hold, hold_comment), nothing else.

The static checks read the file. The live checks run only against ct_actions_scratch (set
CT_ACTIONS_SCRATCH=1 with the PG_* values and the stack up) and never touch the dev database.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from scratch import ENABLED, SKIP_REASON, build_scratch, drop_scratch, psql

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "infra/postgres/migrations/0017_action_hold_writeback.sql"
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)


def _text() -> str:
    assert MIGRATION.exists(), "0017_action_hold_writeback.sql is written"
    return " ".join(MIGRATION.read_text(encoding="utf-8").split())


# --- static checks ---


COLUMNS = "(on_hold, hold_comment)"


def test_the_hold_mirror_grant_is_the_two_hold_columns_and_nothing_else() -> None:
    text = _text()
    grants = re.findall(r"GRANT ([^;]*?) TO ct_actions", text)
    assert grants == [f"UPDATE {COLUMNS} ON ont.invoice"]


def test_the_revoke_comes_before_the_grant_so_a_re_run_is_exact() -> None:
    text = _text()
    revoke = f"REVOKE ALL {COLUMNS} ON ont.invoice FROM ct_actions"
    assert revoke in text
    assert text.index(revoke) < text.index(f"GRANT UPDATE {COLUMNS} ON ont.invoice TO ct_actions")


def test_no_table_wide_or_other_column_grant_to_ct_actions() -> None:
    text = _text()
    assert "ON ont.invoice TO ct_actions" in text  # the one column grant above
    pattern = r"GRANT (SELECT|INSERT|UPDATE|DELETE|ALL)\b(?! \(on_hold, hold_comment\) ON)"
    assert not re.search(pattern, text)


def test_the_header_names_the_only_writer() -> None:
    assert "Only worker._settle writes it" in _text()


# --- live checks ---


def _query(sql: str) -> str:
    done = psql(sql)
    assert done.returncode == 0, "the probe ran: " + done.stderr[-200:]
    return done.stdout.strip()


@pytest.fixture(scope="module")
def scratch() -> object:
    build_scratch()
    try:
        yield None
    finally:
        drop_scratch()


@LIVE
def test_ct_actions_may_update_on_hold_and_hold_comment_only(scratch: object) -> None:
    for column in ("on_hold", "hold_comment"):
        sql = f"SELECT has_column_privilege('ct_actions', 'ont.invoice', '{column}', 'UPDATE');"
        assert _query(sql) == "t", column
    for column in ("amount_eur", "outstanding_eur", "status", "org_id", "erp_name", "due_date"):
        sql = f"SELECT has_column_privilege('ct_actions', 'ont.invoice', '{column}', 'UPDATE');"
        assert _query(sql) == "f", column
    assert _query("SELECT has_table_privilege('ct_actions', 'ont.invoice', 'UPDATE');") == "f"


@LIVE
def test_ct_actions_still_cannot_insert_or_delete_an_invoice(scratch: object) -> None:
    assert _query("SELECT has_table_privilege('ct_actions', 'ont.invoice', 'INSERT');") == "f"
    assert _query("SELECT has_table_privilege('ct_actions', 'ont.invoice', 'DELETE');") == "f"


@LIVE
def test_ct_actions_reads_the_invoice_by_erp_name_and_org(scratch: object) -> None:
    assert (
        _query("SELECT has_column_privilege('ct_actions', 'ont.invoice', 'erp_name', 'SELECT');")
        == "t"
    )
    assert (
        _query("SELECT has_column_privilege('ct_actions', 'ont.invoice', 'org_id', 'SELECT');")
        == "t"
    )


@LIVE
def test_a_second_application_changes_nothing(scratch: object) -> None:
    snapshot = (
        "SELECT md5(coalesce(string_agg(x, ';' ORDER BY x), ''))"
        " FROM ("
        " SELECT n.nspname || '.' || c.relname || '.' || a.attname"
        " || ' ' || e.grantee::regrole::text || ' ' || e.privilege_type AS x"
        " FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " CROSS JOIN LATERAL aclexplode(a.attacl) e"
        " WHERE n.nspname IN ('ont', 'ops') AND a.attnum > 0"
        " UNION ALL"
        " SELECT n.nspname || '.' || c.relname || ' ' || e.grantee::regrole::text || ' '"
        " || e.privilege_type FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " CROSS JOIN LATERAL aclexplode(c.relacl) e WHERE n.nspname IN ('ont', 'ops')"
        ") s;"
    )
    before = _query(snapshot)
    done = psql("BEGIN;\n" + MIGRATION.read_text(encoding="utf-8") + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr[-200:]
    assert _query(snapshot) == before
