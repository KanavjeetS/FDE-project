"""Check actual pg_catalog identity on a new private loopback PG, never an existing DSN."""

from __future__ import annotations

import os

import pytest
from test_kl_cache_postgres import connect as connect
from test_kl_cache_postgres import reader_settings as reader_settings

from ct_dataplane.db import connect_app
from ct_knowledge.bench.safety import require_fixture, verify_connected_fixture

pytestmark = pytest.mark.skipif(
    (os.getenv("CT_KL_CACHE_NATIVE"), os.getenv("CT_KL_CACHE_LOOPBACK")) != ("1", "1"),
    reason="new authenticated private loopback PostgreSQL fixture required",
)


def test_real_named_database_prevents_unintended_cache_write(connect, reader_settings):
    name = "ct_bench_disposable_guard"
    with connect() as owner:
        owner.autocommit = True
        owner.execute("CREATE DATABASE ct_bench_disposable_guard")
    with connect_app(reader_settings) as app, pytest.raises(ValueError, match="not the requested"):
        verify_connected_fixture(app, name)
    settings = {**reader_settings, "PG_DB": name, "PG_HOST": "127.0.0.1"}
    require_fixture(settings, name)
    with connect_app(settings) as app:
        version = verify_connected_fixture(app, name)
        assert version == app.execute("SHOW server_version").fetchone()[0]
        assert app.execute("SELECT to_regnamespace('kl')").fetchone() == (None,)
