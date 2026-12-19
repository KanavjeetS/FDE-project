"""Migration 0013 (Phase 5 hardening): the durable webhook ledger (review C2), the append-only
anchors (C6), and the loader's lost write on the audit chain (C7).

The static checks read the file; the live checks run only against ct_actions_scratch (set
CT_ACTIONS_SCRATCH=1 with the PG_* values and the stack up) and never touch the dev database.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from scratch import ENABLED, SKIP_REASON, build_scratch, drop_scratch, psql

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "infra/postgres/migrations/0013_actions_hardening.sql"
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)


def _text() -> str:
    assert MIGRATION.exists(), "0013_actions_hardening.sql is written"
    return " ".join(MIGRATION.read_text(encoding="utf-8").split())  # spacing does not matter


def test_the_migration_creates_the_webhook_ledger_with_its_key_and_fk() -> None:
    text = _text()
    assert "CREATE TABLE IF NOT EXISTS ops.webhook_request" in text
    assert "of_action_id text NOT NULL" in text
    assert "body_sha256 text NOT NULL" in text
    assert "REFERENCES ont.action (id)" in text
    assert "PRIMARY KEY (of_action_id)" in text


def test_the_ledger_and_the_anchor_are_append_only_by_trigger() -> None:
    text = _text()
    for table in ("ops.webhook_request", "ops.anchor"):
        assert f"ON {table}" in text, table
    assert text.count("ops.refuse_audit_change()") >= 4


def test_the_loader_loses_insert_and_update_on_the_audit_record() -> None:
    text = _text()
    assert "REVOKE INSERT, UPDATE ON ont.audit_record FROM ct_loader" in text


def test_the_service_role_may_insert_and_read_the_ledger_but_not_change_it() -> None:
    text = _text()
    assert "GRANT SELECT, INSERT ON ops.webhook_request TO ct_actions" in text
    assert "UPDATE ON ops.webhook_request" not in text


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
def test_the_loader_cannot_insert_or_update_the_audit_record(scratch: object) -> None:
    assert _query("SELECT has_table_privilege('ct_loader', 'ont.audit_record', 'INSERT');") == "f"
    assert _query("SELECT has_table_privilege('ct_loader', 'ont.audit_record', 'UPDATE');") == "f"


@LIVE
def test_the_loader_keeps_what_it_legitimately_writes(scratch: object) -> None:
    assert _query("SELECT has_table_privilege('ct_loader', 'ont.invoice', 'INSERT');") == "t"
    assert _query("SELECT has_table_privilege('ct_loader', 'ont.invoice', 'UPDATE');") == "t"


@LIVE
def test_the_service_role_inserts_and_reads_the_ledger_only(scratch: object) -> None:
    probes = {
        "INSERT": "t",
        "SELECT": "t",
        "UPDATE": "f",
        "DELETE": "f",
    }
    for privilege, expected in probes.items():
        sql = f"SELECT has_table_privilege('ct_actions', 'ops.webhook_request', '{privilege}');"
        assert _query(sql) == expected, privilege


@LIVE
def test_the_triggers_are_in_place_on_the_ledger_and_the_anchor(scratch: object) -> None:
    sql = (
        "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname IN "
        "('webhook_request_append_only', 'anchor_append_only');"
    )
    assert _query(sql) == "2"


@LIVE
def test_a_second_application_changes_nothing(scratch: object) -> None:
    before = _query(
        "SELECT string_agg(grantee || ':' || privilege_type, ',' ORDER BY grantee, privilege_type)"
        " FROM information_schema.role_table_grants"
        " WHERE table_schema = 'ops' AND table_name = 'webhook_request';"
    )
    done = psql("BEGIN;\n" + MIGRATION.read_text(encoding="utf-8") + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr[-200:]
    after = _query(
        "SELECT string_agg(grantee || ':' || privilege_type, ',' ORDER BY grantee, privilege_type)"
        " FROM information_schema.role_table_grants"
        " WHERE table_schema = 'ops' AND table_name = 'webhook_request';"
    )
    assert before == after
