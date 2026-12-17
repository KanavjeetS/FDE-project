"""The logic login and run ids (Phase 4, task 4.3; PHASE_4_PLAN §5.2). Fake connections only."""

import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from ct_logic import db

RUN_ID = re.compile(r"logic-[0-9]{8}T[0-9]{6}Z(-[0-9]+)?")


class FakeResult:
    rowcount = 1


class FakeConn:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.commits = 0
        self.closed = False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.executed.append(sql)
        return FakeResult()

    def commit(self) -> None:
        self.commits += 1

    def close(self) -> None:
        self.closed = True


def test_connect_logic_switches_role_and_zone_then_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeConn()
    seen: dict[str, dict[str, str]] = {}

    def fake_connect_app(values: dict[str, str]) -> FakeConn:
        seen["values"] = values
        return fake

    monkeypatch.setattr(db, "connect_app", fake_connect_app)
    conn = db.connect_logic({"PG_HOST": "db.local"})
    assert conn is fake
    assert seen["values"] == {"PG_HOST": "db.local"}
    assert fake.executed == ["SET ROLE ct_logic", "SET TIME ZONE 'UTC'"]
    assert fake.commits == 1


def test_connect_logic_closes_the_connection_when_the_role_switch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Refused(FakeConn):
        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
            raise RuntimeError("permission denied to set role")

    refused = Refused()
    monkeypatch.setattr(db, "connect_app", lambda values: refused)
    with pytest.raises(RuntimeError, match="set role"):
        db.connect_logic({"PG_HOST": "db.local"})
    assert refused.closed is True


def test_connect_logic_without_values_reads_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeConn()
    seen: dict[str, dict[str, str]] = {}

    def fake_connect_app(values: dict[str, str]) -> FakeConn:
        seen["values"] = values
        return fake

    monkeypatch.setattr(db, "settings", lambda: {"PG_HOST": "from-settings"})
    monkeypatch.setattr(db, "connect_app", fake_connect_app)
    assert db.connect_logic() is fake
    assert seen["values"] == {"PG_HOST": "from-settings"}


def test_new_run_id_is_the_utc_stamp() -> None:
    run_id = db.new_run_id(datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC), taken=lambda s: False)
    assert run_id == "logic-20261213T090507Z"


def test_new_run_id_converts_an_aware_time_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    run_id = db.new_run_id(datetime(2026, 12, 13, 11, 5, 7, tzinfo=plus_two), taken=lambda s: False)
    assert run_id == "logic-20261213T090507Z"


def test_new_run_id_takes_a_naive_time_as_utc() -> None:
    run_id = db.new_run_id(datetime(2026, 12, 13, 9, 5, 7), taken=lambda s: False)
    assert run_id == "logic-20261213T090507Z"


def test_new_run_id_adds_a_suffix_when_the_base_is_taken() -> None:
    now = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
    taken = {"logic-20261213T090507Z"}
    assert db.new_run_id(now, taken=taken.__contains__) == "logic-20261213T090507Z-1"


def test_new_run_id_counts_up_past_taken_suffixes() -> None:
    now = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
    taken = {"logic-20261213T090507Z", "logic-20261213T090507Z-1"}
    assert db.new_run_id(now, taken=taken.__contains__) == "logic-20261213T090507Z-2"


def test_run_ids_match_the_table_check() -> None:
    now = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
    for taken in (set(), {"logic-20261213T090507Z"}):
        assert RUN_ID.fullmatch(db.new_run_id(now, taken=taken.__contains__))
