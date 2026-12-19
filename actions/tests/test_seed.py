"""Loading actions/config/authority.json into ops.action_authority as the owner (PHASE_5_PLAN A4).

The application role has SELECT only on that table, so the seed runs as the owner login. Live, on
the scratch database (skipped without CT_ACTIONS_SCRATCH=1).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from scratch import AUTHORITY, ENABLED, SKIP_REASON

from ct_actions.config import Settings
from ct_actions.db import connect_owner
from ct_actions.seed import seed_authority

LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
Conn = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def owner(live_settings: Settings) -> Iterator[Conn]:
    connection = connect_owner(replace(live_settings))
    try:
        yield connection
    finally:
        connection.close()


def users_in_table(conn: Conn) -> list[str]:
    rows = conn.execute("SELECT user_code FROM ops.action_authority ORDER BY user_code").fetchall()
    conn.commit()
    return [str(row[0]) for row in rows]


@LIVE
def test_the_seed_loads_every_user_and_a_second_run_changes_nothing(owner: Conn) -> None:
    loaded = seed_authority(owner, AUTHORITY)
    assert loaded == 7
    first = users_in_table(owner)
    assert len(first) == 7
    assert seed_authority(owner, AUTHORITY) == 7
    assert users_in_table(owner) == first


@LIVE
def test_a_user_dropped_from_the_file_is_removed_and_restored_on_reseed(
    owner: Conn, tmp_path: Path
) -> None:
    data = json.loads(AUTHORITY.read_text(encoding="utf-8"))
    data["users"] = [user for user in data["users"] if user["user_code"] != "sam.approver"]
    smaller = tmp_path / "authority.json"
    smaller.write_text(json.dumps(data), encoding="utf-8")
    assert seed_authority(owner, smaller) == 6
    assert "sam.approver" not in users_in_table(owner)
    assert seed_authority(owner, AUTHORITY) == 7
    assert "sam.approver" in users_in_table(owner)


@LIVE
def test_a_file_that_fails_the_authority_schema_is_refused_before_any_write(
    owner: Conn, tmp_path: Path
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps({"users": [{"user_code": "x.y", "roles": ["ADMIN"]}]}), encoding="utf-8"
    )
    before = users_in_table(owner)
    with pytest.raises(ValueError):
        seed_authority(owner, bad)
    assert users_in_table(owner) == before
