"""The connection pool: every connection is ct_web, read-only, UTC, with a 5 s statement timeout."""

from __future__ import annotations

from typing import Any

import pytest
from webapi_support import make_settings

from ct_webapi import db
from ct_webapi.config import Settings


class RecordingConn:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.commits = 0

    def execute(self, sql: str, params: Any = None) -> None:
        self.statements.append(sql)

    def commit(self) -> None:
        self.commits += 1


def test_configure_sets_the_role_timeout_zone_and_read_only_and_commits() -> None:
    conn = RecordingConn()
    db.configure_connection(conn)  # type: ignore[arg-type]
    assert conn.statements == [
        "SET ROLE ct_web",
        "SET statement_timeout = 5000",
        "SET TIME ZONE 'UTC'",
        "SET default_transaction_read_only = on",
    ]
    assert conn.commits == 1  # the SETs are committed, so a rollback cannot drop back to ct_app


def test_the_role_is_ct_web_and_the_timeout_is_five_seconds() -> None:
    assert db.ROLE == "ct_web"
    assert db.STATEMENT_TIMEOUT_MS == 5000


def test_the_pool_logs_in_as_the_app_user_with_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakePool:
        def __init__(self, conninfo: str, **kwargs: Any) -> None:
            captured["conninfo"] = conninfo
            captured.update(kwargs)

    monkeypatch.setattr(db, "ConnectionPool", FakePool)
    settings: Settings = make_settings()
    pool = db.make_pool(settings)
    assert isinstance(pool, FakePool)
    assert captured["conninfo"] == ""  # no connection string, so no password in a log line
    assert captured["open"] is False
    assert captured["min_size"] == 1
    assert captured["max_size"] == 10
    assert captured["configure"] is db.configure_connection
    kwargs = captured["kwargs"]
    assert kwargs["user"] == "ct_app"
    assert kwargs["password"] == settings.pg_app_password
    assert kwargs["host"] == settings.pg_host
    assert kwargs["port"] == settings.pg_port
    assert kwargs["dbname"] == settings.pg_db
