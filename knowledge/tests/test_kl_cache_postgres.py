"""Opt-in cache proof against a *new*, private-socket PostgreSQL cluster.

CT_KL_CACHE_NATIVE=1 plus PostgreSQL initdb/pg_ctl on PATH and pgvector installed.
Never accepts a DSN or connects to an existing installation. Exact-cache path only.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest

from ct_knowledge import cache
from ct_knowledge.answer import Answer
from ct_knowledge.auth import Scope
from ct_knowledge.backend import DbAnswerCache
from ct_knowledge.db import scoped

MIGRATION = Path(__file__).resolve().parents[2] / "infra/postgres/migrations/0016_kl.sql"
A = Scope("alice", frozenset({"user:alice", "group:shipping"}))
B = Scope("bob", frozenset({"user:bob", "group:shipping"}))
pytestmark = pytest.mark.skipif(
    os.getenv("CT_KL_CACHE_NATIVE") != "1", reason="opt-in private PostgreSQL + pgvector fixture"
)


def _section(sql: str, start: str, end: str) -> str:
    first = sql.index(start)
    return sql[first : sql.index(end, first) + len(end)]


@pytest.fixture(scope="module")
def connect() -> Iterator[Callable[..., Any]]:
    initdb, pg_ctl = shutil.which("initdb"), shutil.which("pg_ctl")
    assert initdb and pg_ctl, "native cache proof requested: initdb and pg_ctl are required"
    # The socket directory must be shorter than sockaddr_un.sun_path. mkdtemp is mode 0700.
    with tempfile.TemporaryDirectory(prefix="ctkl-") as root:
        datadir = Path(root, "data")
        tcp = os.getenv("CT_KL_CACHE_LOOPBACK") == "1"
        port = 5432
        password = None
        auth_host = ["--auth-host=reject"]
        if tcp:
            # Only for kernels without AF_UNIX. The private cluster starts successfully before
            # any client opens. A port collision fails pg_ctl, never falls back to another DB.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            password = secrets.token_urlsafe(32)
            pwfile = Path(root, "initpw")
            pwfile.touch(mode=0o600)
            pwfile.write_text(password + "\n", encoding="ascii")
            auth_host = ["--auth-host=scram-sha-256", f"--pwfile={pwfile}"]
        subprocess.run(  # noqa: S603 -- validated installed binary; no shell or remote host
            [
                initdb,
                "-D",
                str(datadir),
                "-U",
                "fixture",
                "--auth-local=trust",
                *auth_host,
                "--encoding=UTF8",
                "--no-locale",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        with (datadir / "postgresql.conf").open("a", encoding="utf-8") as config:
            if tcp:
                config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\n")
                config.write("unix_socket_directories = ''\n")
            else:
                config.write(
                    "\nlisten_addresses = ''\nport = 5432\nunix_socket_permissions = 0700\n"
                )
                config.write("unix_socket_directories = '" + root.replace("'", "''") + "'\n")
        ctl = [pg_ctl, "-D", str(datadir), "-t", "25", "-w"]
        log = Path(root, "server.log")
        try:
            subprocess.run([*ctl, "-l", str(log), "start"], check=True, timeout=35)  # noqa: S603
        except subprocess.CalledProcessError as exc:
            # This is our empty private fixture, never a production server log.
            raise RuntimeError(log.read_text(errors="replace")[-1800:]) from exc
        try:

            def open_local(*, name: str = "ct-cache-test") -> Any:
                return psycopg.connect(
                    host="127.0.0.1" if tcp else root,
                    port=port,
                    password=password,
                    sslmode="disable",
                    user="fixture",
                    dbname="postgres",
                    application_name=name,
                    connect_timeout=5,
                    options="-c statement_timeout=15000",
                )

            # Reuse the actual tables, principal functions and policies from the migration;
            # unrelated ontology, business data, transport and remote identity are not loaded.
            migration = MIGRATION.read_text(encoding="utf-8")
            with open_local() as owner:
                owner.execute("CREATE EXTENSION vector")
                owner.execute("CREATE SCHEMA kl")
                owner.execute("CREATE ROLE ct_kl_reader NOLOGIN NOBYPASSRLS")
                for function in ("current_principals", "current_scope_hash"):
                    owner.execute(
                        _section(migration, f"CREATE OR REPLACE FUNCTION kl.{function}(", "$$;")
                    )
                for table in ("data_version", "answer_cache"):
                    owner.execute(
                        _section(migration, f"CREATE TABLE IF NOT EXISTS kl.{table} (", "\n);")
                    )
                owner.execute("INSERT INTO kl.data_version (id, version) VALUES (1, 0)")
                owner.execute("ALTER TABLE kl.answer_cache ENABLE ROW LEVEL SECURITY")
                for policy in ("read_own_scope", "write_own_scope"):
                    owner.execute(
                        _section(migration, f"CREATE POLICY {policy} ON kl.answer_cache", ";")
                    )
                for grant in (
                    "GRANT USAGE ON SCHEMA kl TO ct_kl_reader",
                    "GRANT USAGE ON ALL SEQUENCES IN SCHEMA kl TO ct_kl_reader",
                    "GRANT SELECT ON kl.data_version TO ct_kl_reader",
                    "GRANT SELECT, INSERT ON kl.answer_cache TO ct_kl_reader",
                ):
                    owner.execute(grant)
            if tcp:
                with open_local() as owner:
                    assert owner.execute("SHOW listen_addresses").fetchone() == ("127.0.0.1",)
                    assert owner.execute("SELECT inet_server_addr()::text").fetchone()[0] in (
                        "127.0.0.1",
                        "127.0.0.1/32",
                    )
                    assert {
                        row[0]
                        for row in owner.execute(
                            "SELECT auth_method FROM pg_hba_file_rules WHERE type = 'host'"
                        )
                    } == {"scram-sha-256"}
            yield open_local
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True, timeout=35)  # noqa: S603


@pytest.fixture(scope="module")
def reader_settings(connect: Callable[..., Any]) -> dict[str, str]:
    from psycopg import sql

    password = secrets.token_urlsafe(32)
    with connect() as owner:
        owner.execute(
            sql.SQL("CREATE ROLE fixture_reader LOGIN NOINHERIT NOBYPASSRLS PASSWORD {}").format(
                sql.Literal(password)
            )
        )
        owner.execute("GRANT ct_kl_reader TO fixture_reader")
        return {
            "PG_HOST": owner.info.host,
            "PG_PORT": str(owner.info.port),
            "PG_DB": owner.info.dbname,
            "PG_APP_USER": "fixture_reader",
            "PG_APP_PASSWORD": password,
            "KL_READER_POOL_SIZE": "1",
        }


@pytest.fixture
def benchmark_api(
    connect: Callable[..., Any], request: pytest.FixtureRequest
) -> Iterator[DbAnswerCache]:
    arm = os.environ.get("CT_KL_CACHE_TRANSPORT_ARM", "")
    if not arm:
        yield DbAnswerCache(connect)  # original historical control; no pool
        return
    settings = request.getfixturevalue("reader_settings")
    if arm == "direct":
        from ct_dataplane.db import connect_app

        yield DbAnswerCache(lambda: connect_app(settings))
    elif arm == "pooled":
        from ct_knowledge.read_pool import make_reader_pool

        pool = make_reader_pool(settings)
        assert pool is not None
        with pool:
            yield DbAnswerCache(pool.connection)
    else:
        raise ValueError("expected direct or pooled benchmark arm")


def test_legacy_epoch_scopes_and_inflight_invalidation(connect: Callable[..., Any]) -> None:
    api = DbAnswerCache(connect)
    question = "How many supplier invoices?"
    answer = Answer("sql", "two invoices", (), None, {})
    with connect() as owner:
        owner.execute(
            "INSERT INTO kl.answer_cache (scope_hash, data_version, question_norm, answer) "
            "VALUES (%s, 0, %s, %s::jsonb)",
            (A.hash(), cache.normalise(question), '{"text":"EUR 900"}'),
        )
    generation, hit = api.get(A, question)
    assert (generation, hit) == (0, None)  # legacy, same question + generation
    api.put(A, question, generation, answer)
    assert api.get(A, question)[1] == answer
    assert api.get(B, question) == (generation, None)  # shared group, different principal set
    with connect() as app, scoped(app, B) as cur:
        cur.execute("SELECT current_user, kl.current_scope_hash()")
        assert cur.fetchone() == ("ct_kl_reader", B.hash())
        cur.execute(
            "SELECT count(*) FROM kl.answer_cache"
        )  # no app predicate: database enforces it
        assert cur.fetchone() == (0,)
    old, hit = api.get(A, "unseen before ingest")
    assert hit is None
    with connect() as owner:
        owner.execute("UPDATE kl.data_version SET version=version+1 WHERE id=1")
        owner.execute("DELETE FROM kl.answer_cache WHERE data_version < 1")
    with pytest.raises(RuntimeError, match="data changed during the request"):
        api.put(A, "unseen before ingest", old, answer)
    assert api.get(A, question) == (old + 1, None)
    assert api.get(A, "unseen before ingest") == (old + 1, None)
    with connect() as owner:
        assert owner.execute("SELECT count(*) FROM kl.answer_cache").fetchone() == (0,)


def test_two_overlapping_writers_publish_one_answer(connect: Callable[..., Any]) -> None:
    api = DbAnswerCache(connect)
    q = "Which synthetic orders are open?"
    version, hit = api.get(A, q)
    assert hit is None
    first = Answer("sql", "first", (), None, {})
    other = Answer("sql", "other", (), None, {})
    # T1 inserts but does not commit. Observe T2 genuinely blocked in PostgreSQL's unique index
    # rather than relying on sleeps or two calls that might have executed sequentially.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connect() as owner, scoped(owner, A) as cur:
            cache.put(cur, A, q, version, first.to_dict())
            contender = DbAnswerCache(lambda: connect(name="ct-cache-contender"))
            future = pool.submit(contender.put, A, q, version, other)
            with connect() as monitor:
                monitor.autocommit = True
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    blocked = monitor.execute(
                        "SELECT EXISTS (SELECT FROM pg_stat_activity "
                        "WHERE application_name = 'ct-cache-contender' "
                        "AND cardinality(pg_blocking_pids(pid)) > 0)"
                    ).fetchone()
                    if blocked == (True,):
                        break
                    if future.done():
                        future.result()
                        pytest.fail("contender finished before first commit")
                    time.sleep(0.015)
                else:
                    pytest.fail("no overlapping writer lock observed")
        future.result(timeout=6)
    assert api.get(A, q) == (version, first)
    with connect() as owner:
        assert owner.execute(
            "SELECT count(*) FROM kl.answer_cache WHERE scope_hash = %s AND question_norm = %s",
            (A.hash(), cache.KEY_PREFIX + q),
        ).fetchone() == (1,)


@pytest.mark.skipif(os.getenv("CT_KL_CACHE_BENCH") != "1", reason="opt-in synthetic latency run")
def test_mixed_scope_exact_lookup_latency(
    connect: Callable[..., Any], benchmark_api: DbAnswerCache
) -> None:
    """Same timed workload works on pre-fix and post-fix sources. No fixed wall-clock threshold."""
    subjects = [
        Scope(f"fixture-{i}", frozenset({f"user:fixture-{i}", "group:fulfilment"}))
        for i in range(8)
    ]
    cache_api = benchmark_api
    with connect() as owner:
        version = owner.execute("SELECT version FROM kl.data_version WHERE id=1").fetchone()[0]
        pg_version = owner.execute("SHOW server_version").fetchone()[0]
    for subject in subjects:
        # Cross-principal answers deliberately differ for the same text.
        with connect() as conn, scoped(conn, subject) as cur:
            for i in range(32):
                q = f"What is the status of synthetic order PO-{i}?"
                answer = Answer("lookup", f"{subject.username}:{i}", (), None, {})
                cache.put(cur, subject, q, version, answer.to_dict())

    def one(subject: Scope, i: int) -> tuple[str, int]:
        q = f"What is the status of synthetic order PO-{i}?"
        start = time.perf_counter_ns()
        observed = cache_api.get(subject, q)
        elapsed = time.perf_counter_ns() - start
        # Baseline returns only Answer|None; candidate returns (version, Answer|None).
        if isinstance(observed, tuple):
            observed_version, hit = observed
            assert observed_version == version
        else:
            hit = observed
        if i >= 32:
            assert hit is None
            return "miss", elapsed
        assert hit is not None and hit.text == f"{subject.username}:{i}"
        return "hit", elapsed

    rng = random.Random(23841)
    cases = [(s, i) for s in subjects for i in range(40)]  # 256 hits, 64 misses per round
    for subject in subjects:
        one(subject, 0)  # exclude connection/driver startup, no pooling
    rounds: list[dict[str, list[int]]] = []
    for _ in range(3):
        rng.shuffle(cases)
        timings: dict[str, list[int]] = {"hit": [], "miss": []}
        for subject, i in cases:
            kind, duration = one(subject, i)
            timings[kind].append(duration)
        rounds.append(timings)
    print(json.dumps({"engine": pg_version, "seed": 23841, "unit": "ns", "rounds": rounds}))
