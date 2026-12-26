"""Opt-in physical PostgreSQL recovery drill, solely on new authenticated loopback clusters."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from ct_knowledge.answer import Answer
from ct_knowledge.audit import AuditRow, PgAuditSink, question_digest
from ct_knowledge.auth import Scope
from ct_knowledge.backend import DbAnswerCache
from ct_knowledge.db import scoped

ROOT = Path(__file__).resolve().parents[2]
A = Scope("alice", frozenset({"user:alice", "group:shipping"}))
B = Scope("bob", frozenset({"user:bob", "group:shipping"}))
Q = "Synthetic inventory count"
PRE_A = Answer("sql", "Alice: 2", (), None, {})
PRE_B = Answer("sql", "Bob: 3", (), None, {})
POST = Answer("sql", "Alice: 4", (), None, {})
pytestmark = pytest.mark.skipif(
    os.getenv("CT_KL_RECOVERY_NATIVE") != "1", reason="opt-in local physical backup/restore"
)


def _binary(name: str) -> str:
    path = shutil.which(name)
    assert path is not None, f"{name} must be installed for requested recovery drill"
    return path


def _run(name: str, *args: str, password: str | None = None, check: bool = True) -> Any:
    # Passwords never appear in arguments, printed receipts or durable outputs.
    env = {**os.environ}
    for key in tuple(env):
        if key.startswith("PG"):
            env.pop(key)
    if password is not None:
        env["PGPASSWORD"] = password
    return subprocess.run(  # noqa: S603 - local installed binaries, fixed loopback scope
        [_binary(name), *args], env=env, check=check, capture_output=True, timeout=90
    )


def _local_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def _server(data: Path, port: int, log: Path) -> Iterator[None]:
    _run(
        "pg_ctl",
        "-D",
        str(data),
        "-l",
        str(log),
        "-w",
        "-t",
        "25",
        "start",
        "-o",
        f"-h 127.0.0.1 -p {port} -c unix_socket_directories='' -c dynamic_shared_memory_type=mmap",
    )
    try:
        yield
    finally:
        _run("pg_ctl", "-D", str(data), "-w", "-t", "25", "-m", "fast", "stop")


def _open(port: int, user: str, password: str) -> Any:
    return psycopg.connect(
        host="127.0.0.1",
        port=port,
        dbname="postgres",
        user=user,
        password=password,
        sslmode="disable",
        connect_timeout=5,
        options="-c statement_timeout=15000",
    )


def _snapshot(conn: Any) -> str:
    values: list[Any] = []
    for statement in (
        "SELECT row_to_json(t) FROM kl.data_version t ORDER BY id",
        "SELECT row_to_json(t) FROM kl.answer_cache t ORDER BY answer_id",
        "SELECT row_to_json(t) FROM kl.query_log t ORDER BY query_id",
        "SELECT rolname, rolsuper, rolinherit, rolcanlogin, rolbypassrls FROM pg_roles "
        "WHERE rolname IN ('ct_app','ct_kl_reader','ct_kl_ingest') ORDER BY rolname",
        "SELECT tablename, policyname, roles, cmd, qual, with_check FROM pg_policies "
        "WHERE schemaname='kl' ORDER BY tablename, policyname",
    ):
        values.append(conn.execute(statement).fetchall())
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def _check_boundary(app: Any, scope: Scope, count: int) -> None:
    with app() as conn, scoped(conn, scope, vector_search=False) as cur:
        cur.execute("SELECT current_user, kl.current_scope_hash()")
        assert cur.fetchone() == ("ct_kl_reader", scope.hash())
        # No app-side WHERE clause: database RLS itself must block the other user's rows.
        cur.execute("SELECT count(*) FROM kl.answer_cache")
        assert cur.fetchone() == (count,)
        cur.execute("SELECT has_table_privilege(current_user, 'kl.query_log', 'INSERT')")
        assert cur.fetchone() == (True,)
        cur.execute("SELECT has_table_privilege(current_user, 'kl.query_log', 'DELETE')")
        assert cur.fetchone() == (False,)
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        app() as conn,
        scoped(conn, scope, vector_search=False) as cur,
    ):
        cur.execute("DELETE FROM kl.query_log")
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        app() as conn,
        scoped(conn, scope, vector_search=False) as cur,
    ):
        other = B if scope == A else A
        cur.execute(
            "INSERT INTO kl.answer_cache (scope_hash, data_version, question_norm, answer) "
            "VALUES (%s, 0, 'forged-synthetic', '{}'::jsonb)",
            (other.hash(),),
        )


def _audit(app: Any, phase: str) -> None:
    PgAuditSink(app).write(
        AuditRow(
            "alice",
            "answer",
            "ok",
            1,
            {
                "phase": phase,
                "question_sha256": question_digest(Q),
                "token": "not-a-real-secret",
            },
        )
    )


def _generation(app: Any, old: int) -> None:
    with app() as conn:
        conn.execute("SET LOCAL ROLE ct_kl_ingest")
        bumped = conn.execute(
            "UPDATE kl.data_version SET version=version+1 WHERE id=1 RETURNING version"
        ).fetchone()
        assert bumped == (old + 1,)
        conn.execute("DELETE FROM kl.answer_cache WHERE data_version < %s", (old + 1,))


def test_physical_backup_restore_rollback() -> None:
    with tempfile.TemporaryDirectory(prefix="fde-recovery-") as root:
        directory = Path(root)
        source, backup, corrupt = (directory / name for name in ("source", "backup", "corrupt"))
        password, app_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        pwfile = directory / "initpw"
        pwfile.touch(mode=0o600)
        pwfile.write_text(password + "\n", encoding="ascii")
        _run(
            "initdb",
            "-D",
            str(source),
            "-U",
            "fixture",
            "--auth=scram-sha-256",
            f"--pwfile={pwfile}",
            "--encoding=UTF8",
            "--no-locale",
        )
        pwfile.unlink()
        port = _local_port()
        receipt: dict[str, Any] = {}
        with _server(source, port, directory / "source.log"):

            def owner() -> Any:
                return _open(port, "fixture", password)

            def app() -> Any:
                return _open(port, "ct_app", app_password)

            with owner() as conn:
                assert conn.execute("SHOW listen_addresses").fetchone() == ("127.0.0.1",)
                assert {
                    row[0]
                    for row in conn.execute(
                        "SELECT auth_method FROM pg_hba_file_rules WHERE type='host'"
                    )
                } == {"scram-sha-256"}
                # Exact migrations; explicit local-only extension limitation where required.
                init = (ROOT / "infra/postgres/init/001_schemas.sql").read_text()
                has_trgm = conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name='pg_trgm')"
                ).fetchone()[0]
                if not has_trgm:
                    assert os.getenv("CT_KL_RECOVERY_ALLOW_NO_TRGM") == "1"
                    init = init.replace("CREATE EXTENSION IF NOT EXISTS pg_trgm;", "")
                conn.execute(init)
                migrations = sorted((ROOT / "infra/postgres/migrations").glob("*.sql"))
                for migration in migrations:
                    conn.execute(migration.read_text())
                conn.execute(
                    sql.SQL("ALTER ROLE ct_app PASSWORD {}").format(sql.Literal(app_password))
                )
                receipt.update(
                    pg=conn.execute("SHOW server_version").fetchone()[0],
                    vector=conn.execute(
                        "SELECT extversion FROM pg_extension WHERE extname='vector'"
                    ).fetchone()[0],
                    pg_trgm=has_trgm,
                    migrations=len(migrations),
                )
            cache = DbAnswerCache(app)
            gen, hit = cache.get(A, Q)
            assert (gen, hit) == (0, None)
            cache.put(A, Q, gen, PRE_A)
            cache.put(B, Q, gen, PRE_B)
            _audit(app, "checkpoint")
            assert cache.get(A, Q) == (gen, PRE_A)
            assert cache.get(B, Q) == (gen, PRE_B)
            _check_boundary(app, A, 1)
            _check_boundary(app, B, 1)
            with owner() as conn:
                checkpoint = _snapshot(conn)
                assert conn.execute("SELECT detail->>'token' FROM kl.query_log").fetchone() == (
                    "[redacted]",
                )
            _run(
                "pg_basebackup",
                "-D",
                str(backup),
                "-h",
                "127.0.0.1",
                "-p",
                str(port),
                "-U",
                "fixture",
                "--no-password",
                "--wal-method=stream",
                "--checkpoint=fast",
                "--manifest-checksums=SHA256",
                password=password,
            )
            _run("pg_verifybackup", str(backup))
            receipt["backup_manifest_sha256"] = hashlib.sha256(
                (backup / "backup_manifest").read_bytes()
            ).hexdigest()
            # Negative path against a copy, not the actual verified backup.
            shutil.copytree(backup, corrupt)
            with (corrupt / "PG_VERSION").open("ab") as handle:
                handle.write(b"corrupt")
            assert _run("pg_verifybackup", str(corrupt), check=False).returncode != 0
            receipt["corrupt_backup_refused"] = True
            # Committed activity after the checkpoint MUST disappear on rollback.
            _generation(app, gen)
            cache.put(A, Q, gen + 1, POST)
            _audit(app, "after-checkpoint")
            with owner() as conn:
                post = _snapshot(conn)
                assert post != checkpoint
            assert cache.get(A, Q) == (gen + 1, POST)
            assert cache.get(B, Q) == (gen + 1, None)

        # Restart the active database before rollback; ensure its later writes really were durable.
        with _server(source, port, directory / "restart.log"):
            with owner() as conn:
                assert _snapshot(conn) == post
            assert cache.get(A, Q) == (gen + 1, POST)

        # Restore under a NEW data directory and port, not an in-place overwrite.
        port = _local_port()
        _run("pg_verifybackup", str(backup))
        with _server(backup, port, directory / "restore.log"):
            with owner() as conn:
                assert _snapshot(conn) == checkpoint
                assert conn.execute(
                    "SELECT array_agg(detail->>'phase' ORDER BY query_id) FROM kl.query_log"
                ).fetchone() == (["checkpoint"],)
            assert cache.get(A, Q) == (gen, PRE_A)
            assert cache.get(B, Q) == (gen, PRE_B)
            _check_boundary(app, A, 1)
            _check_boundary(app, B, 1)
            with pytest.raises(psycopg.Error), owner() as conn:
                conn.execute("DELETE FROM kl.query_log")
            # Write again after restore. A fresh epoch must invalidate both old scope caches.
            _generation(app, gen)
            with pytest.raises(RuntimeError, match="data changed"):
                cache.put(A, Q, gen, PRE_A)
            assert cache.get(A, Q) == cache.get(B, Q) == (gen + 1, None)
            cache.put(B, Q, gen + 1, POST)
            _audit(app, "after-restore")
            assert cache.get(B, Q) == (gen + 1, POST)
            _check_boundary(app, A, 0)
            _check_boundary(app, B, 1)
            with owner() as conn:
                rows = conn.execute(
                    "SELECT query_id, detail->>'phase' FROM kl.query_log ORDER BY query_id"
                ).fetchall()
                assert [row[1] for row in rows] == ["checkpoint", "after-restore"]
                assert rows[1][0] > rows[0][0]
                after_restore = _snapshot(conn)
        with _server(backup, port, directory / "restore-restart.log"):
            with owner() as conn:
                assert _snapshot(conn) == after_restore
            assert cache.get(B, Q) == (gen + 1, POST)
            _check_boundary(app, A, 0)
        receipt.update(
            checkpoint_digest=checkpoint,
            post_checkpoint_digest=post,
            final_restored_digest=after_restore,
            recovered_generation=gen,
            final_generation=gen + 1,
            status="passed",
            committed_after_checkpoint_lost=True,
        )
    assert not directory.exists()
    receipt["cleanup_verified"] = True
    print("NATIVE_RECOVERY " + json.dumps(receipt, sort_keys=True))
