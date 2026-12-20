"""Live check of migration 0012 (Phase 5, task 5.1) and of actions/config/authority.json.

Spec: docs/phases/PHASE_5_PLAN.md sections 2 (A2, A3, A4, A10) and task 5.1. Written first, red
until infra/postgres/migrations/0012_actions.sql and actions/config/authority.json exist.

Runs only against ct_actions_scratch. This module builds it from the init script and every
migration in name order (0001..0012) inside one transaction, and drops it afterwards. The dev
database and the Phase 4 scratch databases are never named. Postgres is reached through
`docker compose exec postgres psql` as the container's owner login (the same way
infra/scripts/scratch_logic_db.sh works), so no password is read or printed. Each probe runs
inside BEGIN ... ROLLBACK, so the scratch database keeps no change between tests.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from scratch import ENV_FILE, require_env_file

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "infra/postgres/migrations"
MIGRATION = MIGRATIONS / "0012_actions.sql"
INIT = REPO / "infra/postgres/init/001_schemas.sql"
AUTHORITY = REPO / "actions/config/authority.json"

SCRATCH = "ct_actions_scratch"
ROLE = "ct_actions"
ALLOWED_DATABASES = ("postgres", SCRATCH)
ROLES = ("AP_CLERK", "AP_MANAGER", "BUYER", "APPROVER")
EXPECTED_PERSONS = {
    "ana.clerk": ["AP_CLERK"],
    "mia.manager": ["AP_MANAGER"],
    "mo.manager2": ["AP_MANAGER"],
    "ben.buyer": ["BUYER"],
    "alex.approver": ["APPROVER"],
    "sam.approver": ["APPROVER"],
    "nora.norole": [],
}

# Every privilege ct_actions holds after 0012 (plan A2), as "object privilege" lines.
GRANTS_0012 = [
    "schema ont USAGE",
    "schema ops USAGE",
    "ont.action INSERT",
    "ont.action SELECT",
    "ont.action(_loaded_at) UPDATE",
    "ont.action(_ont_hash) UPDATE",
    "ont.action(approver_id) UPDATE",
    "ont.action(state) UPDATE",
    "ont.audit_record INSERT",
    "ont.audit_record SELECT",
    "ont.employee SELECT",
    "ont.exception SELECT",
    "ont.invoice SELECT",
    "ont.purchase_order SELECT",
    "ont.supplier SELECT",
    "ops.action_authority SELECT",
    "ops.anchor INSERT",
    "ops.anchor SELECT",
    "ops.anchor_id_seq USAGE",
    "ops.audit_payload INSERT",
    "ops.audit_payload SELECT",
    "ops.outbox INSERT",
    "ops.outbox SELECT",
    "ops.outbox UPDATE",
    "ops.outbox_id_seq USAGE",
]

# Grants that later migrations add to ct_actions. Each entry is documented with its source file.
GRANTS_ADDED_LATER = {
    # 0013_actions_hardening.sql, section 3: the durable webhook ledger (SELECT, INSERT only).
    "0013_actions_hardening.sql": [
        "ops.webhook_request INSERT",
        "ops.webhook_request SELECT",
    ],
    # 0014_workbench.sql, section 3: the triage row, the exception status column, the clock row.
    "0014_workbench.sql": [
        "ops.exception_triage INSERT",
        "ops.exception_triage SELECT",
        "ops.exception_triage UPDATE",
        "ont.exception(status) UPDATE",
        "ops.clock SELECT",
        "ops.clock UPDATE",
    ],
    # 0015_assistant.sql and 0016_kl.sql grant nothing to ct_actions (checked by grep).
    # 0017_action_hold_writeback.sql: the hold mirror, the two hold columns only (ADR-25).
    "0017_action_hold_writeback.sql": [
        "ont.invoice(hold_comment) UPDATE",
        "ont.invoice(on_hold) UPDATE",
    ],
}

EXPECTED_GRANTS = sorted(
    GRANTS_0012 + [grant for later in GRANTS_ADDED_LATER.values() for grant in later]
)

GRANT_LINES = r"""
SELECT line FROM (
  SELECT n.nspname || '.' || c.relname || ' ' || a.privilege_type AS line
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
       CROSS JOIN LATERAL aclexplode(c.relacl) a
  WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = 'ct_actions')
  UNION ALL
  SELECT n.nspname || '.' || c.relname || '(' || t.attname || ') ' || a.privilege_type
  FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
       JOIN pg_namespace n ON n.oid = c.relnamespace
       CROSS JOIN LATERAL aclexplode(t.attacl) a
  WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = 'ct_actions')
  UNION ALL
  SELECT 'schema ' || n.nspname || ' ' || a.privilege_type
  FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a
  WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = 'ct_actions')
) s ORDER BY line;
"""

# Hash of every ACL on ont and ops, every trigger, and the ct_ role flags and memberships. Equal
# before and after a second application of the migration means the re-run changed nothing.
FINGERPRINT = r"""
SELECT md5(string_agg(line, E'\n' ORDER BY line)) FROM (
  SELECT 'acl ' || n.nspname || '.' || c.relname || ' '
         || coalesce(pg_get_userbyid(a.grantee), 'PUBLIC') || ' ' || a.privilege_type AS line
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
       CROSS JOIN LATERAL aclexplode(c.relacl) a
  WHERE n.nspname IN ('ont', 'ops')
  UNION ALL
  SELECT 'col ' || n.nspname || '.' || c.relname || '(' || t.attname || ') '
         || coalesce(pg_get_userbyid(a.grantee), 'PUBLIC') || ' ' || a.privilege_type
  FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
       JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(t.attacl) a
  WHERE n.nspname IN ('ont', 'ops')
  UNION ALL
  SELECT 'trg ' || tgname || ' ' || tgrelid::regclass::text FROM pg_trigger WHERE NOT tgisinternal
  UNION ALL
  SELECT 'role ' || rolname || ' ' || rolcanlogin::text || ' ' || rolsuper::text
  FROM pg_roles WHERE rolname LIKE 'ct%'
  UNION ALL
  SELECT 'member ' || r.rolname || ' ' || u.rolname || ' ' || m.inherit_option::text || ' '
         || m.set_option::text
  FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
) s;
"""

# Rows the owner writes before a probe: one organization, one action, one audit record with its
# payload. The audit triggers only fire on rows, so the probes need these.
SEED_AUDIT = """
INSERT INTO ont.organization (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                              name)
VALUES ('org.ct.test', 'ct', 'org-test', 'load-test', now(), repeat('a', 64), 'Test org');
INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash, org_id,
                        action_type, state, requester_id, approver_id, ai_assisted, target_key)
VALUES ('act.ct.test1', 'ct', 'act-test1', 'load-test', now(), repeat('b', 64), 'org.ct.test',
        'HoldInvoice', 'ACCEPTED', 'ana.clerk', NULL, false, 'invoice.test1');
INSERT INTO ont.audit_record (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                              org_id, hash_prev, hash, created_at, action_key)
VALUES ('aud.ct.test1', 'ct', 'aud-test1', 'load-test', now(), repeat('c', 64), 'org.ct.test',
        NULL, repeat('d', 64), now(), 'act.ct.test1');
INSERT INTO ops.audit_payload (audit_id, payload)
VALUES ('aud.ct.test1', '{"request": {"hold": true}}'::jsonb);
"""

RESULT = re.compile(r"RESULT=(allowed|insufficient|refused)")

AUDIT_WRITES = {
    "update_audit_record": "UPDATE ont.audit_record SET hash = hash WHERE id = 'aud.ct.test1'",
    "delete_audit_record": "DELETE FROM ont.audit_record WHERE id = 'aud.ct.test1'",
    "truncate_audit_record": "TRUNCATE ont.audit_record, ops.audit_payload",
    "update_audit_payload": (
        "UPDATE ops.audit_payload SET payload = payload WHERE audit_id = 'aud.ct.test1'"
    ),
    "delete_audit_payload": "DELETE FROM ops.audit_payload WHERE audit_id = 'aud.ct.test1'",
    "truncate_audit_payload": "TRUNCATE ops.audit_payload",
}

DENIED_FOR_ROLE = {
    "update_audit_record": AUDIT_WRITES["update_audit_record"],
    "delete_audit_record": AUDIT_WRITES["delete_audit_record"],
    "truncate_audit_record": AUDIT_WRITES["truncate_audit_record"],
    "update_audit_payload": AUDIT_WRITES["update_audit_payload"],
    "delete_audit_payload": AUDIT_WRITES["delete_audit_payload"],
    "truncate_audit_payload": AUDIT_WRITES["truncate_audit_payload"],
    "update_action_org": "UPDATE ont.action SET org_id = org_id WHERE id = 'act.ct.test1'",
    "delete_action": "DELETE FROM ont.action WHERE id = 'act.ct.test1'",
    "delete_supplier": "DELETE FROM ont.supplier WHERE false",
    "delete_invoice": "DELETE FROM ont.invoice WHERE false",
    "write_authority": (
        "INSERT INTO ops.action_authority (user_code, roles, limit_eur) "
        "VALUES ('x.y', ARRAY['BUYER']::text[], 1)"
    ),
}

ALLOWED_FOR_ROLE = {
    "update_action_state": "UPDATE ont.action SET state = 'EXECUTED' WHERE id = 'act.ct.test1'",
    "insert_outbox": (
        "INSERT INTO ops.outbox (action_id, step, payload, state) "
        "VALUES ('act.ct.test1', 'hold', '{}'::jsonb, 'pending')"
    ),
    "update_outbox": "UPDATE ops.outbox SET state = 'sent' WHERE false",
    "insert_anchor": (
        "INSERT INTO ops.anchor (head_hash, record_count, anchored_at, store_key, lock_state) "
        "VALUES (repeat('e', 64), 1, now(), 'anchors/head.json', 'unsupported')"
    ),
}


def psql(script: str, db: str = SCRATCH) -> subprocess.CompletedProcess[str]:
    """Run SQL in the postgres container as the owner login. `db` is one of ALLOWED_DATABASES."""
    assert db in ALLOWED_DATABASES, db
    return subprocess.run(  # noqa: S603 - fixed argv; the database name is checked above
        [  # noqa: S607 - docker and env come from PATH, as in the Phase 4 scratch helper
            "env",
            "-u",
            "OPENFGA_STORE_ID",
            "docker",
            "compose",
            "--env-file",
            str(ENV_FILE),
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
    """Run a script that must succeed and return its stdout lines."""
    done = psql(script, db)
    assert done.returncode == 0, done.stderr
    return [line for line in done.stdout.splitlines() if line.strip()]


def probe(statement: str, *, role: str | None = None, extra: str = "") -> str:
    """Run one statement as `role` (or the owner) and return allowed, insufficient or refused.

    insufficient: the grants denied it. refused: the audit trigger raised. Any other error fails
    the test. The seed rows and the statement share one transaction that is rolled back.
    """
    set_role = f"SET ROLE {role};\n" if role else ""
    reset_role = "RESET ROLE;\n" if role else ""
    script = (
        "BEGIN;\n"
        + SEED_AUDIT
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
    assert done.returncode == 0, done.stderr
    found = RESULT.findall(done.stderr)
    assert len(found) == 1, done.stderr
    return found[0]


def migration_text() -> str:
    return MIGRATION.read_text(encoding="utf-8")


def all_migrations_text() -> str:
    """Every migration in sorted name order, as `make db-migrate` replays them (cat *.sql)."""
    return "".join(
        path.read_text(encoding="utf-8") + "\n" for path in sorted(MIGRATIONS.glob("*.sql"))
    )


def load_authority() -> Any:
    return json.loads(AUTHORITY.read_text(encoding="utf-8"))


def lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


@pytest.fixture(scope="module")
def scratch() -> Iterator[str]:
    """Build ct_actions_scratch from the init script and all migrations, drop it afterwards.
    Skipped, with the reason, when the env file docker compose needs is absent (a fresh clone)."""
    require_env_file()
    drop = f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n"
    done = psql(drop, db="postgres")
    assert done.returncode == 0, done.stderr
    done = psql(f"CREATE DATABASE {SCRATCH};\n", db="postgres")
    assert done.returncode == 0, done.stderr
    migrations = sorted(MIGRATIONS.glob("*.sql"))
    build = INIT.read_text(encoding="utf-8") + "\n"
    build += "".join(path.read_text(encoding="utf-8") + "\n" for path in migrations)
    try:
        done = psql("BEGIN;\n" + build + "\nCOMMIT;\n")
        assert done.returncode == 0, done.stderr
        yield SCRATCH
    finally:
        psql(drop, db="postgres")


# 1. Objects -------------------------------------------------------------------------------------


def test_new_tables_and_role_exist(scratch: str) -> None:
    out = run_ok(
        "SELECT concat_ws('|', to_regclass('ops.outbox') IS NOT NULL,"
        " to_regclass('ops.audit_payload') IS NOT NULL,"
        " to_regclass('ops.action_authority') IS NOT NULL,"
        " to_regclass('ops.anchor') IS NOT NULL,"
        " EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_actions'));\n",
        scratch,
    )
    assert out == ["t|t|t|t|t"]


def test_role_is_nologin_and_ct_app_reaches_it_with_set_only(scratch: str) -> None:
    flags = run_ok(
        "SELECT concat_ws('|', rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,"
        " rolreplication, rolbypassrls) FROM pg_roles WHERE rolname = 'ct_actions';\n",
        scratch,
    )
    assert flags == ["f|f|f|f|f|f"]
    membership = run_ok(
        "SELECT concat_ws('|', m.inherit_option, m.set_option) FROM pg_auth_members m"
        " JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member"
        " WHERE r.rolname = 'ct_actions' AND u.rolname = 'ct_app';\n",
        scratch,
    )
    assert membership == ["f|t"]


def test_grants_are_exactly_plan_a2(scratch: str) -> None:
    lines = run_ok(GRANT_LINES, scratch)
    assert sorted(lines) == EXPECTED_GRANTS


NO_ACCESS_QUERY = """
SELECT concat_ws('|',
  (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('raw', 'stg', 'trainer') AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')),
  (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('raw', 'stg', 'trainer') AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
      AND (has_table_privilege('ct_actions', c.oid, 'SELECT')
        OR has_table_privilege('ct_actions', c.oid, 'INSERT')
        OR has_table_privilege('ct_actions', c.oid, 'UPDATE')
        OR has_table_privilege('ct_actions', c.oid, 'DELETE')
        OR has_table_privilege('ct_actions', c.oid, 'TRUNCATE'))),
  (SELECT count(*) FROM pg_namespace WHERE nspname IN ('raw', 'stg', 'trainer')
    AND has_schema_privilege('ct_actions', nspname, 'USAGE')));
"""


def test_no_privilege_on_raw_stg_or_trainer(scratch: str) -> None:
    out = run_ok(NO_ACCESS_QUERY, scratch)
    total, granted, schemas = out[0].split("|")
    assert int(total) > 0
    assert granted == "0"
    assert schemas == "0"


# 2. Audit tables: the role cannot change them -----------------------------------------------


@pytest.mark.parametrize("name", sorted(DENIED_FOR_ROLE))
def test_ct_actions_is_denied(scratch: str, name: str) -> None:
    assert probe(DENIED_FOR_ROLE[name], role=ROLE) == "insufficient", name


@pytest.mark.parametrize("name", sorted(ALLOWED_FOR_ROLE))
def test_ct_actions_is_allowed(scratch: str, name: str) -> None:
    assert probe(ALLOWED_FOR_ROLE[name], role=ROLE) == "allowed", name


def test_ct_actions_cannot_update_or_delete_even_with_a_grant(scratch: str) -> None:
    grant = f"GRANT UPDATE, DELETE, TRUNCATE ON ont.audit_record, ops.audit_payload TO {ROLE};\n"
    assert probe(AUDIT_WRITES["update_audit_record"], role=ROLE, extra=grant) == "refused"
    assert probe(AUDIT_WRITES["delete_audit_record"], role=ROLE, extra=grant) == "refused"


# 3. The trigger refuses every change for every role, the owner included --------------------


@pytest.mark.parametrize("name", sorted(AUDIT_WRITES))
def test_trigger_refuses_for_the_owner(scratch: str, name: str) -> None:
    assert probe(AUDIT_WRITES[name]) == "refused", name


# 4. Re-running the migration -----------------------------------------------------------------


def test_second_application_changes_nothing(scratch: str) -> None:
    script = "BEGIN;\n" + FINGERPRINT + all_migrations_text() + "\n" + FINGERPRINT + "ROLLBACK;\n"
    lines = run_ok(script, scratch)
    assert len(lines) == 2, lines
    assert lines[0] == lines[1]


def test_second_application_removes_hand_added_grants(scratch: str) -> None:
    script = (
        "BEGIN;\n"
        f"GRANT DELETE ON ont.supplier TO {ROLE};\n"
        f"GRANT UPDATE ON ont.action TO {ROLE};\n"
        + migration_text()
        + "\n"
        + "SELECT concat_ws('|',"
        f" has_table_privilege('{ROLE}', 'ont.supplier', 'DELETE'),"
        f" has_table_privilege('{ROLE}', 'ont.action', 'UPDATE'),"
        f" has_column_privilege('{ROLE}', 'ont.action', 'state', 'UPDATE'));\n"
        "ROLLBACK;\n"
    )
    assert run_ok(script, scratch) == ["f|f|t"]


# 5. actions/config/authority.json --------------------------------------------------------------


def test_authority_json_has_roles_threshold_and_the_test_persons() -> None:
    data = load_authority()
    assert sorted(data["roles"]) == sorted(ROLES)
    assert data["second_approval_over_eur"] == 10000
    users = data["users"]
    assert isinstance(users, list)
    codes = [user["user_code"] for user in users]
    assert len(codes) == len(set(codes))
    roles_by_code = {code: user["roles"] for code, user in zip(codes, users, strict=True)}
    assert roles_by_code == EXPECTED_PERSONS


def test_authority_json_limits_are_sane() -> None:
    users = load_authority()["users"]
    assert isinstance(users, list)
    limits = {user["user_code"]: user["limit_eur"] for user in users}
    for user in users:
        assert isinstance(user["limit_eur"], int | float), user
        assert 0 <= user["limit_eur"] <= 1_000_000, user
        assert user["enabled"] is True, user
        assert set(user["roles"]) <= set(ROLES), user
    assert limits["alex.approver"] == 50000
    assert limits["sam.approver"] == 1000
    assert limits["nora.norole"] == 0


def test_authority_rows_load_into_the_table(scratch: str) -> None:
    users = load_authority()["users"]
    assert isinstance(users, list)
    values = ",\n".join(
        "("
        + lit(user["user_code"])
        + ", ARRAY["
        + ", ".join(lit(role) for role in user["roles"])
        + "]::text[], "
        + format(user["limit_eur"], ".2f")
        + ", "
        + ("true" if user["enabled"] else "false")
        + ")"
        for user in users
    )
    script = (
        "BEGIN;\n"  # noqa: S608 - literals built from the repo's own authority.json, not input
        "INSERT INTO ops.action_authority (user_code, roles, limit_eur, enabled) VALUES\n"
        + values
        + ";\nSELECT count(*) FROM ops.action_authority;\nROLLBACK;\n"
    )
    assert run_ok(script, scratch) == [str(len(users))]


@pytest.mark.parametrize(
    "values",
    [
        "('x.y', ARRAY['ADMIN']::text[], 1.00, true)",
        "('x.y', ARRAY['BUYER']::text[], -1.00, true)",
    ],
)
def test_authority_table_refuses_unknown_role_and_negative_limit(scratch: str, values: str) -> None:
    done = psql(
        "BEGIN;\nINSERT INTO ops.action_authority (user_code, roles, limit_eur, enabled)"
        f" VALUES {values};\nROLLBACK;\n",
        scratch,
    )
    assert done.returncode != 0
    assert "violates check constraint" in done.stderr
