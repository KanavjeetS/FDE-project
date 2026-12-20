"""Fixtures of the Gate 6 checks (Phase 6, task 6.10).

The checks need the running stack (the dev database and the ERPNext backend), the target the picker
wrote and the record the browser suite wrote. Missing evidence fails the check: Gate 6 never passes
on a skip. Settings come from the root tests/conftest.py (.env, then the environment).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from .support import E2E_FILE, TARGET_FILE, Connection, erp_session, owner_connection, read_json


@pytest.fixture(scope="session")
def target() -> dict[str, Any]:
    if not TARGET_FILE.is_file():
        pytest.fail("no target.json: run make gate6 (tests.gate6.pick_target writes it)")
    return read_json(TARGET_FILE)


@pytest.fixture(scope="session")
def e2e_record() -> dict[str, Any]:
    if not E2E_FILE.is_file():
        pytest.fail("no e2e.json: the browser suite (G6.1) did not write its record")
    return read_json(E2E_FILE)


@pytest.fixture
def owner(settings: dict[str, str]) -> Iterator[Connection]:
    conn = owner_connection(settings)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture(scope="session")
def erp(settings: dict[str, str]) -> Iterator[httpx.Client]:
    _container, http = erp_session(settings)
    try:
        yield http
    finally:
        http.close()
