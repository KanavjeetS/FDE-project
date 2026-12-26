"""Shared helpers of the ct_webapi tests: settings, a scripted fake connection and pool, cookies.

The fakes answer by a marker: a SQL text that contains the marker gets the rows of the answer. A
marker with several answers queued gives them in order, and the last one repeats.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient

from ct_webapi import auth
from ct_webapi.auth import SessionUser
from ct_webapi.config import Settings

TOKEN = "sentinel-actions-token-webapi"  # noqa: S105 (a test double, not a credential)
PASSWORD = "sentinel-pg-password-webapi"  # noqa: S105 (a test double, not a credential)
SECRET = "t" * 64


class LoopbackClient(TestClient):
    """Model the supported local transport, without special cases in server code."""

    def __init__(self, app: Any, **kwargs: Any) -> None:
        kwargs.setdefault("base_url", "http://127.0.0.1")
        kwargs.setdefault("client", ("127.0.0.1", 54000))
        super().__init__(app, **kwargs)


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "pg_host": "localhost",
        "pg_port": 5432,
        "pg_db": "controltower",
        "pg_app_user": "ct_app",
        "pg_app_password": PASSWORD,
        "org_id": "org.ct.fixture",
        "actions_url": "http://actions.test",
        "actions_token": TOKEN,
        "session_secret": SECRET.encode("ascii"),
        "erp_public_url": "http://erp.test",
        "clock_admins": frozenset({"mia.manager"}),
        "port": 8090,
    }
    base.update(overrides)
    return Settings(**base)


class FakeCursor:
    def __init__(self, rows: Sequence[Sequence[Any]]) -> None:
        self._rows = [tuple(row) for row in rows]

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeConn:
    """A connection that answers by marker. `calls` records every (sql, params) it was asked."""

    def __init__(
        self, answers: Mapping[str, Sequence[Sequence[Sequence[Any]]]] | None = None
    ) -> None:
        self.answers: dict[str, list[Sequence[Sequence[Any]]]] = {
            key: list(value) for key, value in (answers or {}).items()
        }
        self.calls: list[tuple[str, Any]] = []
        self.commits = 0

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        text = " ".join(sql.split())  # markers are matched on single-spaced SQL
        self.calls.append((text, params))
        for marker, queue in self.answers.items():
            if marker in text:
                rows = queue.pop(0) if len(queue) > 1 else queue[0]
                return FakeCursor(rows)
        raise AssertionError(f"no fake answer for this SQL: {text[:120]}")

    def commit(self) -> None:
        self.commits += 1


class FakePool:
    """Stands in for psycopg_pool.ConnectionPool: `connection()` hands out one FakeConn."""

    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.opened = False
        self.closed = False

    @contextmanager
    def connection(self) -> Iterator[FakeConn]:
        yield self.conn

    def open(self, wait: bool = False) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True


def sql_calls(conn: FakeConn) -> list[str]:
    return [" ".join(sql.split()) for sql, _ in conn.calls]


def login(
    client: Any,
    settings: Settings,
    *,
    user_code: str = "mia.manager",
    roles: tuple[str, ...] = ("AP_MANAGER",),
    limit: str | None = None,
) -> str:
    """Put a signed session cookie on the test client (no sign-in call). Returns the CSRF token."""
    user = SessionUser(
        user_code=user_code,
        roles=frozenset(roles),
        limit_eur=None if limit is None else Decimal(limit),
        csrf=auth.new_csrf(),
    )
    token = auth.issue_token(settings.session_secret, user, now=int(time.time()))
    client.cookies.set(auth.SESSION_COOKIE, token)
    return user.csrf
