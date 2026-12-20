"""The Postgres pool of the BFF (PHASE_6_PLAN W2).

The BFF logs in as ct_app and runs every connection under `SET ROLE ct_web` (migration 0014: SELECT
only). The SET statements are committed before a connection is handed out, so a later rollback
cannot drop back to ct_app. Each connection is also read-only at the session level and has a 5 s
statement timeout. The password goes in the pool's keyword arguments, never in a connection string.
"""

from __future__ import annotations

from typing import Any, Final, Protocol

from psycopg_pool import ConnectionPool

from ct_webapi.config import Settings

ROLE: Final = "ct_web"
STATEMENT_TIMEOUT_MS: Final = 5000
MIN_SIZE: Final = 1
MAX_SIZE: Final = 10


class SessionConn(Protocol):
    def execute(self, sql: str, params: Any = None) -> Any: ...

    def commit(self) -> None: ...


def configure_connection(conn: SessionConn) -> None:
    """Set the role, the timeout, the zone and the read-only default, then commit them."""
    conn.execute(f"SET ROLE {ROLE}")
    conn.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}")
    conn.execute("SET TIME ZONE 'UTC'")
    conn.execute("SET default_transaction_read_only = on")
    conn.commit()


def make_pool(settings: Settings) -> ConnectionPool[Any]:
    """A pool of connections as ct_app (not opened yet: the application opens it at start)."""
    return ConnectionPool(
        "",
        kwargs={
            "host": settings.pg_host,
            "port": settings.pg_port,
            "dbname": settings.pg_db,
            "user": settings.pg_app_user,
            "password": settings.pg_app_password,
        },
        min_size=MIN_SIZE,
        max_size=MAX_SIZE,
        open=False,
        configure=configure_connection,
        name="ct_webapi",
    )
