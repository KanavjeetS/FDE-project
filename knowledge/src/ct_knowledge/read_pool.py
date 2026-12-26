"""Opt-in bounded connections for scoped knowledge reads; never shared with the audit writer."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import Any

from psycopg.pq import TransactionStatus
from psycopg_pool import ConnectionPool

from ct_dataplane.db import app_password
from ct_knowledge.answer import ConfigError

MAX_SIZE = 16
WAIT_SECONDS = 1.0


def _restrict(conn: Any) -> None:
    conn.execute("SET ROLE ct_kl_reader", prepare=False)


def _configure(conn: Any) -> None:
    # Never risk using the owner/superuser as a pool login (even through bad PG_APP_USER config).
    row = conn.execute(
        "SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = session_user"
    ).fetchone()
    if row != (False,):
        raise RuntimeError("knowledge reader pool requires an unprivileged application login")
    _restrict(conn)


def _reset(conn: Any) -> None:
    # The service commits only its explicit scoped transaction. Roll back anything a borrower
    # left open, including aborted transactions; never commit unfinished work at check-in.
    if conn.info.transaction_status in (TransactionStatus.INTRANS, TransactionStatus.INERROR):
        conn.rollback()
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("knowledge reader connection did not return idle")
    conn.autocommit = True
    conn.prepare_threshold = None  # DISCARD ALL also deallocates server-side prepared statements.
    conn.execute("DISCARD ALL", prepare=False)
    _restrict(conn)


def _check(conn: Any) -> None:
    row = conn.execute(
        "SELECT current_user, NULLIF(current_setting('ct.principals', true), '')", prepare=False
    ).fetchone()
    if row != ("ct_kl_reader", None):
        raise RuntimeError("knowledge reader connection is not clean")


class ReaderPool:
    """Synchronous sanitization: no reset task or unclaimed session can outlive shutdown."""

    def __init__(self, pool: ConnectionPool[Any]) -> None:
        self._pool = pool

    def __enter__(self) -> ReaderPool:
        self._pool.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as conn:
            try:
                yield conn
            finally:
                try:
                    _reset(conn)
                except BaseException:
                    # Never requeue a socket that failed rollback/reset, even on cancellation.
                    conn.close()
                    raise

    def get_stats(self) -> dict[str, int]:
        return self._pool.get_stats()


def make_reader_pool(values: Mapping[str, str]) -> ReaderPool | None:
    """Return a closed lazy pool; zero (default) retains fresh per-read connections."""
    raw = values.get("KL_READER_POOL_SIZE", "0").strip()
    try:
        size = int(raw)
    except ValueError as exc:
        raise ConfigError("KL_READER_POOL_SIZE must be an integer from 0 to 16") from exc
    if not 0 <= size <= MAX_SIZE:
        raise ConfigError("KL_READER_POOL_SIZE must be an integer from 0 to 16")
    if size == 0:
        return None
    return ReaderPool(
        ConnectionPool(
            "",
            kwargs={
                "host": values.get("PG_HOST", "localhost"),
                "port": int(values.get("PG_PORT", "5432")),
                "dbname": values.get("PG_DB", "controltower"),
                "user": values.get("PG_APP_USER", "ct_app"),
                "password": app_password(values),
                "autocommit": True,
                "prepare_threshold": None,
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c idle_in_transaction_session_timeout=5000",
            },
            min_size=0,
            max_size=size,
            max_waiting=2 * size,
            timeout=WAIT_SECONDS,
            max_idle=60,
            max_lifetime=900,
            reconnect_timeout=15,
            open=False,
            configure=_configure,
            check=_check,
            name="ct_knowledge_reader",
        )
    )
