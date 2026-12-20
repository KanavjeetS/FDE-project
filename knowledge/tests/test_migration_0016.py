"""Migration 0016 (Phase 8, task 8.1): the kl tables, row-level security, roles and views.

The static checks read the file. The live checks build the scratch database ct_kl_scratch from the
init script and every migration in name order, through `docker compose exec postgres psql` as the
container's owner (the way actions/tests/scratch.py does), so no password is read or printed. They
never touch the dev database. Set CT_KL_SCRATCH=1 with the core stack up to run them.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "infra/postgres/migrations"
MIGRATION = MIGRATIONS / "0016_kl.sql"
INIT = REPO / "infra/postgres/init/001_schemas.sql"
SCRATCH: Final = "ct_kl_scratch"
ENABLED: Final = os.environ.get("CT_KL_SCRATCH") == "1"
SKIP_REASON: Final = (
    "live test: set CT_KL_SCRATCH=1 with the core stack up (docker compose --profile core)"
)
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)

# Test principal sets (D6). Each is the transaction's ct.principals value.
BUYER: Final = "user:ct-buyer,role:buyer,group:procurement"
ANALYST: Final = "user:ct-legal,role:analyst,group:legal"
NOBODY: Final = "user:ct-nobody"
NO_ROLE: Final = "user:ct-norole,group:procurement"

TABLES_WITH_RLS: Final = (
    "document",
    "doc_location",
    "chunk",
    "doc_link",
    "dataset",
    "dataset_column",
    "answer_cache",
)


def scope_hash(principals: str) -> str:
    """The D9 scope hash: sha256 of the sorted, distinct principals joined by a comma."""
    joined = ",".join(sorted(set(principals.split(","))))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


# Static checks ---------------------------------------------------------------------------------


def _text() -> str:
    assert MIGRATION.exists(), "0016_kl.sql is written"
    return " ".join(MIGRATION.read_text(encoding="utf-8").split())  # spacing does not matter


def test_the_migration_creates_the_kl_tables_with_pgvector_and_hnsw() -> None:
    text = _text()
    for table in (
        "kl.document",
        "kl.doc_location",
        "kl.chunk",
        "kl.doc_link",
        "kl.dataset",
        "kl.dataset_column",
        "kl.embedding_cache",
        "kl.data_version",
        "kl.answer_cache",
        "kl.user_principal",
        "kl.query_log",
        "kl.bench_run",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in text, table
    assert "embedding vector(384) NOT NULL" in text
    assert "question_vec vector(384)" in text
    assert "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)" in text
    assert "tsv tsvector GENERATED ALWAYS AS" in text
    assert "USING gin (principals)" in text
    assert "USING gin (tsv)" in text


def test_the_roles_are_nologin_and_granted_to_the_application_login() -> None:
    text = _text()
    for role in ("ct_kl_ingest", "ct_kl_reader"):
        assert f"CREATE ROLE {role} NOLOGIN" in text, role
        assert f"GRANT {role} TO ct_app WITH INHERIT FALSE, SET TRUE" in text, role
    assert "NOBYPASSRLS" in text


def test_row_level_security_is_on_for_every_table_that_holds_permissioned_content() -> None:
    text = _text()
    for table in TABLES_WITH_RLS:
        assert f"ALTER TABLE kl.{table} ENABLE ROW LEVEL SECURITY" in text, table
    assert "principals && kl.current_principals()" in text
    assert "scope_hash = kl.current_scope_hash()" in text


def test_every_kl_view_is_security_invoker() -> None:
    text = _text()
    views = text.count("CREATE OR REPLACE VIEW kl.")
    assert views == 9
    assert text.count("WITH (security_invoker = true)") == views


def test_the_reader_is_never_granted_raw_ops_or_the_principal_table() -> None:
    statements = MIGRATION.read_text(encoding="utf-8").split(";")
    reader = [
        s for s in statements if "ct_kl_reader" in s and s.lstrip().upper().startswith("GRANT")
    ]
    assert reader, "the reader has grants"
    for statement in reader:
        assert not re.search(r"\b(raw|stg|ops|trainer)\.", statement), statement
        assert "user_principal" not in statement, statement


def test_the_query_log_is_append_only_by_trigger() -> None:
    text = _text()
    assert "BEFORE UPDATE OR DELETE ON kl.query_log" in text
    assert "BEFORE TRUNCATE ON kl.query_log" in text
    assert text.count("ops.refuse_audit_change()") >= 2


def test_the_migration_holds_no_secret() -> None:
    assert "password" not in _text().lower()


# Live checks: scratch database ----------------------------------------------------------------


def _psql(script: str, db: str = SCRATCH) -> subprocess.CompletedProcess[str]:
    """Run SQL in the postgres container as the owner. `db` is the scratch database or postgres."""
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


def _build() -> None:
    done = _psql(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n", db="postgres")
    assert done.returncode == 0, done.stderr
    done = _psql(f"CREATE DATABASE {SCRATCH};\n", db="postgres")
    assert done.returncode == 0, done.stderr
    build = INIT.read_text(encoding="utf-8") + "\n"
    build += "".join(
        path.read_text(encoding="utf-8") + "\n" for path in sorted(MIGRATIONS.glob("*.sql"))
    )
    done = _psql("BEGIN;\n" + build + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr


_SEED = """
INSERT INTO ont.organization (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
    name)
VALUES ('org.ct.test', 'bpi', 'org-test', 'load-test', now(), repeat('a', 64), 'Test organisation');
INSERT INTO ont.supplier (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash, org_id,
    vendor_code, name, blocked_for_invoices)
VALUES ('sup.bpi.V0042', 'bpi', 'sup-v0042', 'load-test', now(), repeat('b', 64), 'org.ct.test',
    'V0042', 'Test supplier', false);
INSERT INTO kl.document (content_hash, canonical, status, title, mime_type, source_system,
    near_group_id)
VALUES (repeat('1', 64), true, 'approved', 'Procurement handbook', 'text/plain', 'sharepoint',
        'ng-1'),
       (repeat('2', 64), true, 'signed', 'Legal memo', 'text/plain', 'sharepoint', 'ng-2');
INSERT INTO kl.doc_location (source_system, source_uri, content_hash, principals)
VALUES ('sharepoint', 'sp://procurement/handbook.txt', repeat('1', 64), ARRAY['group:procurement']),
       ('sharepoint', 'sp://legal/memo.txt', repeat('2', 64), ARRAY['group:legal']);
INSERT INTO kl.chunk (content_hash, ord, text, embedding, principals, near_group_id)
VALUES (repeat('1', 64), 0, 'Buyers approve purchase orders under the limit.',
        array_fill(0.1::real, ARRAY[384])::vector, ARRAY['group:procurement'], 'ng-1'),
       (repeat('2', 64), 0, 'Privileged legal memo on a supplier dispute.',
        array_fill(0.2::real, ARRAY[384])::vector, ARRAY['group:legal'], 'ng-2');
INSERT INTO kl.doc_link (content_hash, object_type, object_key, validated)
VALUES (repeat('2', 64), 'supplier', 'sup.bpi.V0042', true);
INSERT INTO kl.dataset (dataset_id, name, source_uri, row_count, principals)
VALUES ('ds-invoices', 'Invoices extract', 'tables/invoices.csv', 3, ARRAY['role:analyst']);
INSERT INTO kl.dataset_column (dataset_id, column_name, dtype)
VALUES ('ds-invoices', 'amount_eur', 'numeric');
INSERT INTO kl.query_log (username, tool, outcome) VALUES ('ct-seed', 'seed', 'ok');
"""


@pytest.fixture(scope="module")
def scratch() -> Iterator[None]:
    _build()
    done = _psql(_SEED)
    try:
        assert done.returncode == 0, done.stderr[-300:]
        yield None
    finally:
        _psql(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n", db="postgres")


def _as_reader_raw(principals: str | None, select: str) -> subprocess.CompletedProcess[str]:
    """Run one statement as ct_kl_reader. principals None means ct.principals is never set."""
    lines = ["BEGIN;", "SET LOCAL ROLE ct_kl_reader;"]
    if principals is not None:
        lines.append(f"SELECT set_config('ct.principals', '{principals}', true) \\gset")
    lines.append(select)
    lines.append("COMMIT;")
    return _psql("\n".join(lines) + "\n")


def _as_reader(principals: str | None, select: str) -> str:
    done = _as_reader_raw(principals, select)
    assert done.returncode == 0, done.stderr[-300:]
    return done.stdout.strip()


def _query(sql: str) -> str:
    done = _psql(sql)
    assert done.returncode == 0, done.stderr[-300:]
    return done.stdout.strip()


@LIVE
def test_the_reader_sees_only_the_chunks_of_its_own_principals(scratch: None) -> None:
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.chunk;") == "1"
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.chunk WHERE text LIKE 'Privileged%';") == "0"
    # Positive control: the owner of the legal group does see the row.
    assert (
        _as_reader(ANALYST, "SELECT count(*) FROM kl.chunk WHERE text LIKE 'Privileged%';") == "1"
    )


@LIVE
def test_no_principals_or_an_unrelated_user_reads_no_permissioned_row(scratch: None) -> None:
    for table in ("document", "doc_location", "chunk", "doc_link", "dataset", "dataset_column"):
        count = f"SELECT count(*) FROM kl.{table};"  # noqa: S608 - table from a fixed tuple above
        assert _as_reader(None, count) == "0", table
        assert _as_reader(NOBODY, count) == "0", table
    # Positive control: the same table is populated for a user who holds the right principal.
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.document;") == "1"


@LIVE
def test_a_document_is_visible_only_through_a_principal_of_one_of_its_locations(
    scratch: None,
) -> None:
    assert (
        _as_reader(BUYER, "SELECT string_agg(title, ',') FROM kl.document;")
        == "Procurement handbook"
    )
    assert _as_reader(ANALYST, "SELECT string_agg(title, ',') FROM kl.document;") == "Legal memo"
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.doc_link;") == "0"
    assert _as_reader(ANALYST, "SELECT count(*) FROM kl.doc_link;") == "1"
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.dataset_column;") == "0"


@LIVE
def test_the_ontology_views_need_a_role_and_the_base_tables_are_not_readable(scratch: None) -> None:
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.v_supplier;") == "1"
    assert _as_reader(NOBODY, "SELECT count(*) FROM kl.v_supplier;") == "0"
    # Right group, no role: the ontology predicate still shows nothing.
    assert _as_reader(NO_ROLE, "SELECT count(*) FROM kl.v_supplier;") == "0"
    # The reader holds column rights only, never the base table: a column it was not granted fails.
    denied = _as_reader_raw(BUYER, "SELECT contact_email FROM ont.supplier;")
    assert denied.returncode != 0
    assert "permission denied" in denied.stderr


@LIVE
def test_the_reader_cannot_reach_raw_ops_or_the_principal_table(scratch: None) -> None:
    probes = {
        "has_schema_privilege('ct_kl_reader', 'raw', 'USAGE')": "f",
        "has_schema_privilege('ct_kl_reader', 'ops', 'USAGE')": "f",
        "has_table_privilege('ct_kl_reader', 'kl.user_principal', 'SELECT')": "f",
        "has_table_privilege('ct_kl_reader', 'ont.supplier', 'SELECT')": "f",
        "has_column_privilege('ct_kl_reader', 'ont.supplier', 'contact_email', 'SELECT')": "f",
        # Positive control: the granted ontology column is readable.
        "has_column_privilege('ct_kl_reader', 'ont.supplier', 'vendor_code', 'SELECT')": "t",
        "has_table_privilege('ct_app', 'kl.user_principal', 'SELECT')": "t",
    }
    for probe, expected in probes.items():
        assert _query(f"SELECT {probe};") == expected, probe


@LIVE
def test_the_reader_cannot_change_a_kl_row_and_the_query_log_is_append_only(
    scratch: None,
) -> None:
    denied = _as_reader_raw(ANALYST, "UPDATE kl.chunk SET text = 'changed';")
    assert denied.returncode != 0
    assert "permission denied" in denied.stderr
    denied = _as_reader_raw(ANALYST, "SELECT count(*) FROM kl.query_log;")
    assert denied.returncode != 0
    assert "permission denied" in denied.stderr
    # The reader may write its own log line (positive control for the insert right).
    logged = _as_reader_raw(
        ANALYST,
        "INSERT INTO kl.query_log (username, tool, outcome) VALUES ('ct-legal', 'ask', 'ok');",
    )
    assert logged.returncode == 0, logged.stderr[-300:]
    # Nobody updates or truncates the log, the owner included (the trigger refuses it).
    changed = _psql("UPDATE kl.query_log SET outcome = 'error';")
    assert changed.returncode != 0
    assert "append-only" in changed.stderr
    truncated = _psql("TRUNCATE kl.query_log;")
    assert truncated.returncode != 0
    assert "append-only" in truncated.stderr


@LIVE
def test_the_answer_cache_is_scoped_by_the_whole_principal_set(scratch: None) -> None:
    # The SQL scope hash equals the Python formula (D9), and no principals means no scope.
    assert _as_reader(ANALYST, "SELECT kl.current_scope_hash();") == scope_hash(ANALYST)
    assert _as_reader(None, "SELECT kl.current_scope_hash() IS NULL;") == "t"
    cached = _as_reader_raw(
        ANALYST,
        "INSERT INTO kl.answer_cache (scope_hash, data_version, question_norm, answer) "
        "VALUES (kl.current_scope_hash(), 0, 'invoices on hold', '{\"text\": \"x\"}'::jsonb);",
    )
    assert cached.returncode == 0, cached.stderr[-300:]
    # Positive control: the analyst reads its own entry.
    assert _as_reader(ANALYST, "SELECT count(*) FROM kl.answer_cache;") == "1"
    # The buyer asking the same question sees no entry of another scope (D9 step e).
    assert _as_reader(BUYER, "SELECT count(*) FROM kl.answer_cache;") == "0"
    assert _as_reader(None, "SELECT count(*) FROM kl.answer_cache;") == "0"
    # The buyer cannot write an entry under the analyst's scope.
    forged = _as_reader_raw(
        BUYER,
        "INSERT INTO kl.answer_cache (scope_hash, data_version, question_norm, answer) "  # noqa: S608
        f"VALUES ('{scope_hash(ANALYST)}', 0, 'forged', '{{}}'::jsonb);",
    )
    assert forged.returncode != 0
    assert "row-level security" in forged.stderr


_VIEW_COUNT_SQL = (
    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'kl' AND c.relkind = 'v';"
)
_PLAIN_VIEW_COUNT_SQL = (
    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'kl' AND c.relkind = 'v' "
    "AND NOT coalesce(c.reloptions @> ARRAY['security_invoker=true'], false);"
)
_RLS_COUNT_SQL = (
    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'kl' AND c.relrowsecurity AND c.relname = ANY(ARRAY["
    "'document', 'doc_location', 'chunk', 'doc_link', 'dataset', 'dataset_column', "
    "'answer_cache']);"
)


@LIVE
def test_the_catalog_has_security_invoker_views_and_rls_on_every_permissioned_table(
    scratch: None,
) -> None:
    assert _query(_VIEW_COUNT_SQL) == "9"
    assert _query(_PLAIN_VIEW_COUNT_SQL) == "0"
    assert _query(_RLS_COUNT_SQL) == str(len(TABLES_WITH_RLS))


_SNAPSHOT = """
SELECT md5(coalesce(string_agg(x, '|' ORDER BY x), ''))
FROM (
    SELECT 'g:' || grantee || ':' || table_name || ':' || privilege_type AS x
    FROM information_schema.role_table_grants WHERE table_schema = 'kl'
    UNION ALL
    SELECT 'p:' || tablename || ':' || policyname || ':' || cmd
    FROM pg_policies WHERE schemaname = 'kl'
    UNION ALL
    SELECT 'c:' || count(*)::text FROM kl.chunk
    UNION ALL
    SELECT 'v:' || version::text FROM kl.data_version
) AS s;
"""


@LIVE
def test_a_second_application_changes_nothing(scratch: None) -> None:
    before = _query(_SNAPSHOT)
    done = _psql("BEGIN;\n" + MIGRATION.read_text(encoding="utf-8") + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr[-300:]
    after = _query(_SNAPSHOT)
    assert before == after
    assert _query("SELECT count(*) FROM kl.data_version;") == "1"
