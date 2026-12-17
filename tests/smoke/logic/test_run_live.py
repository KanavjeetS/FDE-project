"""Live: one logic run on the scratch fixture (PHASE_4_PLAN sections 7.1 (4.18), 8.2, 8.3).

Each test opens its own copy of ct_logic_scratch_tpl (built by scratch_logic_db.sh create), so the
tests do not depend on one another. The dev database is never named here, and the CLI entry points
are only run against a scratch copy (their connect_logic is replaced).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from ct_logic import clock, exceptions, export, replay, report
from ct_logic import run as run_module
from ct_logic.engine import ZenEngine
from ct_logic.reference import ReferenceEngine
from ct_logic.run import LockHeld, RunResult, main, run
from ct_logic.types import END_OF_TIME, RULE_IDS

from .spec_support import Conn, Found, assert_matches, load_expected

EXPECTED_TOTAL = (
    34  # PHASE_4_PLAN section 8.2: R1 4, R2 2, R3 4, R4 2, R5 5, R6 3, R7 5, R8 2, DQ1 7
)
LC_A_CLOCK = datetime(2018, 2, 15, 23, 59, 59, tzinfo=UTC)
DECLARE_FIXTURE = {"D1": 0, "D2": 3, "D3": 0, "D4": 0, "D5": 0, "D6": 1, "D7": 0}
Open = Callable[[str], Conn]


class _Ctx:
    """Stands in for connect_logic(): the same scratch connection, left open on exit."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def __enter__(self) -> Conn:
        return self._conn

    def __exit__(self, *exc: object) -> bool:
        return False


@pytest.fixture
def open_copy(settings: dict[str, str]) -> Iterator[Open]:
    """A fresh copy of the template per name; every connection and copy is closed afterwards."""
    admin = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname="postgres",
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
        autocommit=True,
    )
    opened: list[Conn] = []
    names: list[str] = []

    def open_(name: str) -> Conn:
        assert name.startswith("ct_logic_scratch_run_"), name
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name} TEMPLATE ct_logic_scratch_tpl")
        admin.execute(f"GRANT CONNECT ON DATABASE {name} TO ct_app")
        names.append(name)
        conn: Conn = psycopg.connect(
            host=settings["PG_HOST"],
            port=int(settings["PG_PORT"]),
            dbname=name,
            user=settings.get("PG_APP_USER", "ct_app"),
            password=settings["PG_APP_PASSWORD"],
        )
        opened.append(conn)
        with conn.cursor() as cursor:
            cursor.execute("SET ROLE ct_logic")
            cursor.execute("SET TIME ZONE 'UTC'")
        conn.commit()
        return conn

    try:
        yield open_
    finally:
        for conn in opened:
            conn.rollback()
            conn.close()
        for name in names:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()


def _now() -> datetime:
    return datetime.now(UTC)


def _run(
    conn: Conn,
    as_of: datetime,
    *,
    engine: object | None = None,
    export_path: Path | None = None,
    **kwargs: Any,
) -> RunResult:
    return run(
        conn,
        as_of=as_of,
        engine=engine or ZenEngine(),  # type: ignore[arg-type]
        export_path=export_path,
        now=_now,
        **kwargs,
    )


def _scalar(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def _open_by_rule(conn: Conn) -> dict[str, dict[str, Found]]:
    """The active exceptions of each rule, keyed by item (purchase order for R5)."""
    rows = conn.execute(
        "SELECT e.rule_id, d.item_id, d.po_id, e.severity, d.reason, e.value_at_risk_eur, "
        "d.recommended_action FROM ont.exception AS e "
        "JOIN ops.exception_detail AS d ON d.exception_id = e.id "
        "WHERE e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED') ORDER BY e.id COLLATE \"C\""
    ).fetchall()
    found: dict[str, dict[str, Found]] = {rule: {} for rule in RULE_IDS}
    for rule, item_id, po_id, severity, reason, value, action in rows:
        key = str(item_id) if item_id is not None else str(po_id)
        assert key not in found[str(rule)], f"two {rule} exceptions on {key}"
        found[str(rule)][key] = Found(
            key=key,
            rule=str(rule),
            severity=str(severity),
            reason=str(reason),
            value=value,
            action=None if action is None else str(action),
            target=None,
        )
    return found


def _snapshot(conn: Conn) -> tuple[object, ...]:
    """Everything a second identical run must leave alone (the logic_run row is new by design)."""
    return (
        _scalar(
            conn,
            "SELECT md5(coalesce(string_agg(id || ':' || _ont_hash, ',' "
            "ORDER BY id COLLATE \"C\"), '')) FROM ont.exception",
        ),
        _scalar(conn, "SELECT count(*) FROM ops.exception_event"),
        _scalar(
            conn,
            "SELECT md5(coalesce(string_agg(exception_id || priority::text, ',' "
            "ORDER BY exception_id COLLATE \"C\"), '')) FROM ops.exception_detail",
        ),
        _scalar(
            conn,
            "SELECT md5(coalesce(string_agg(id || ':' || coalesce(risk_score::text, '') || ':' "
            "|| _ont_hash, ',' ORDER BY id COLLATE \"C\"), '')) FROM ont.supplier",
        ),
    )


def _export_lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_end_run_opens_exactly_the_section_8_2_set(open_copy: Open, tmp_path: Path) -> None:
    conn = open_copy("ct_logic_scratch_run_end")
    result = _run(conn, END_OF_TIME, export_path=tmp_path / "end.jsonl")
    expected = load_expected()
    found = _open_by_rule(conn)
    for rule in RULE_IDS:
        assert_matches(found[rule], [e for e in expected.end if e.rule == rule], f"{rule} at end")
    assert sum(len(by_key) for by_key in found.values()) == EXPECTED_TOTAL
    assert result.counts["item_facts_rebuilt"] is True
    assert result.counts["declare"] == DECLARE_FIXTURE
    suppliers = _scalar(conn, "SELECT count(*) FROM ont.supplier")
    assert result.counts["risk"]["suppliers"] == suppliers  # type: ignore[index]
    lines = _export_lines(tmp_path / "end.jsonl")
    assert len(lines) == EXPECTED_TOTAL
    assert all(set(line) == set(export.EXPORT_FIELDS) for line in lines)
    ids = [str(line["id"]) for line in lines]
    assert ids == sorted(ids)


def test_second_identical_run_changes_nothing(open_copy: Open, tmp_path: Path) -> None:
    conn = open_copy("ct_logic_scratch_run_twice")
    first = _run(conn, END_OF_TIME, export_path=tmp_path / "a.jsonl")
    before = _snapshot(conn)
    second = _run(conn, END_OF_TIME, export_path=tmp_path / "b.jsonl")
    for rule in RULE_IDS:
        counts = second.counts[rule]
        assert isinstance(counts, dict)
        assert counts["opened"] == counts["updated"] == counts["resolved"] == 0, rule
        assert counts["reopened"] == 0, rule
        assert counts["unchanged"] == counts["fired"], rule
    assert sum(int(second.counts[rule]["fired"]) for rule in RULE_IDS) == EXPECTED_TOTAL  # type: ignore[index]
    assert second.counts["item_facts_rebuilt"] is False
    assert second.counts["risk"]["suppliers_changed"] == 0  # type: ignore[index]
    assert second.counts["declare"] == first.counts["declare"]
    assert second.export_sha256 == first.export_sha256
    assert _snapshot(conn) == before
    statuses = conn.execute(
        'SELECT status FROM ops.logic_run ORDER BY run_id COLLATE "C"'
    ).fetchall()
    assert [row[0] for row in statuses] == ["ok", "ok"]


def test_reference_twin_writes_the_same_export_bytes(open_copy: Open, tmp_path: Path) -> None:
    zen = _run(
        open_copy("ct_logic_scratch_run_zen"),
        END_OF_TIME,
        engine=ZenEngine(),
        export_path=tmp_path / "zen.jsonl",
    )
    ref = _run(
        open_copy("ct_logic_scratch_run_ref"),
        END_OF_TIME,
        engine=ReferenceEngine(),
        export_path=tmp_path / "ref.jsonl",
    )
    assert zen.export_sha256 is not None
    assert ref.export_sha256 == zen.export_sha256
    assert (tmp_path / "zen.jsonl").read_bytes() == (tmp_path / "ref.jsonl").read_bytes()


def test_clock_checks_of_section_8_2_and_the_lc_a_round_trip(open_copy: Open) -> None:
    conn = open_copy("ct_logic_scratch_run_clock")
    expected = load_expected()
    for when, by_key in expected.at.items():
        _run(conn, when)  # the dict is in clock order
        found = _open_by_rule(conn)
        for key, entries in by_key.items():
            for entry in entries:
                wanted = {k: v for k, v in found[entry.rule].items() if k == key}
                assert_matches(wanted, [entry], f"{entry.rule} at {when.date()}")

    _run(conn, END_OF_TIME)
    lc_a = exceptions.exception_id("R1", "poi.bpi.LC-A")
    status = conn.execute(
        "SELECT e.status, d.resolved_by FROM ont.exception AS e "
        "JOIN ops.exception_detail AS d ON d.exception_id = e.id WHERE e.id = %s",
        (lc_a,),
    ).fetchone()
    assert status == ("RESOLVED", "engine")

    _run(conn, LC_A_CLOCK)
    status = conn.execute("SELECT status FROM ont.exception WHERE id = %s", (lc_a,)).fetchone()
    assert status == ("OPEN",)
    reopened = _scalar(
        conn,
        "SELECT count(*) FROM ops.exception_event WHERE exception_id = %s AND kind = 'REOPENED' "
        "AND as_of = %s",
        (lc_a, LC_A_CLOCK),
    )
    assert reopened == 1


def test_path_through_clocks_equals_a_direct_end_run(open_copy: Open, tmp_path: Path) -> None:
    path_conn = open_copy("ct_logic_scratch_run_path")
    path_file = tmp_path / "path.jsonl"
    for when in (datetime(2018, 2, 15, tzinfo=UTC), datetime(2018, 4, 6, tzinfo=UTC), END_OF_TIME):
        _run(path_conn, when, export_path=path_file)
    direct_conn = open_copy("ct_logic_scratch_run_direct")
    direct_file = tmp_path / "direct.jsonl"
    _run(direct_conn, END_OF_TIME, export_path=direct_file)

    def without_resolved(lines: list[dict[str, object]]) -> list[dict[str, object]]:
        return [line for line in lines if line["status"] != "RESOLVED"]

    assert without_resolved(_export_lines(path_file)) == without_resolved(
        _export_lines(direct_file)
    )
    assert len(_export_lines(direct_file)) == EXPECTED_TOTAL


def test_a_second_run_is_refused_while_one_holds_the_lock(
    open_copy: Open,
    settings: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = open_copy("ct_logic_scratch_run_lock")
    holder = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname="ct_logic_scratch_run_lock",
        user=settings.get("PG_APP_USER", "ct_app"),
        password=settings["PG_APP_PASSWORD"],
    )
    try:
        holder.execute("SELECT pg_advisory_lock(hashtext('ct_logic'))")
        holder.commit()
        with pytest.raises(LockHeld):
            _run(conn, END_OF_TIME)
        monkeypatch.setattr(run_module, "connect_logic", lambda: _Ctx(conn))
        assert main(["--as-of", "end"]) == 4
        assert "another logic run" in capsys.readouterr().err
        holder.execute("SELECT pg_advisory_unlock(hashtext('ct_logic'))")
        holder.commit()
    finally:
        holder.close()
    assert _scalar(conn, "SELECT count(*) FROM ops.logic_run") == 0
    assert _run(conn, END_OF_TIME).counts["item_facts_rebuilt"] is True


def test_a_failed_export_is_recorded_as_failed_and_the_lock_is_released(
    open_copy: Open, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = open_copy("ct_logic_scratch_run_failed")

    def broken(conn_: object, path: Path) -> str:
        raise RuntimeError("disk full")

    monkeypatch.setattr(export, "export", broken)
    with pytest.raises(RuntimeError, match="disk full"):
        _run(conn, END_OF_TIME, export_path=tmp_path / "x.jsonl")
    monkeypatch.undo()
    assert _scalar(conn, "SELECT status FROM ops.logic_run ORDER BY started_at DESC LIMIT 1") == (
        "failed"
    )
    again = _run(conn, END_OF_TIME, export_path=tmp_path / "y.jsonl")
    assert again.export_sha256 is not None
    assert _scalar(conn, "SELECT count(*) FROM ops.logic_run WHERE status = 'ok'") == 1


def test_rules_and_stages_can_be_switched_off(open_copy: Open) -> None:
    conn = open_copy("ct_logic_scratch_run_subset")
    light = _run(conn, END_OF_TIME, rules=("R1", "R3"), risk=False, declare=False)
    assert set(light.counts) >= {"R1", "R3"}
    assert "R2" not in light.counts
    assert light.counts["risk"] == {}
    assert light.counts["declare"] == {}
    assert _scalar(conn, "SELECT count(*) FROM ont.exception WHERE rule_id = 'R2'") == 0


def test_replay_runs_each_tick_and_leaves_the_clock_at_the_last(
    open_copy: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = open_copy("ct_logic_scratch_run_replay")
    monkeypatch.setattr(replay, "connect_logic", lambda: _Ctx(conn))
    code = replay.main(
        ["--from", "2018-02-15T00:00:00Z", "--to", "2018-04-06T00:00:00Z", "--step", "30d"]
    )
    assert code == 0
    assert _scalar(conn, "SELECT count(*) FROM ops.logic_run WHERE status = 'ok'") == 3
    state = clock.get(conn)
    assert state.as_of == datetime(2018, 4, 6, tzinfo=UTC)
    assert state.mode == "FROZEN"


def test_report_counts_match_the_fixture_and_the_cli_writes_it(
    open_copy: Open, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = open_copy("ct_logic_scratch_run_report")
    _run(conn, END_OF_TIME)
    inputs = report.collect(conn, "end")
    assert sum(inputs.fires.values()) == EXPECTED_TOTAL
    assert inputs.conformance["D2"] == 3
    assert inputs.conformance["D6"] == 1
    assert 0 < inputs.synthetic_exceptions <= EXPECTED_TOTAL  # R5 relies on the synthetic limits
    monkeypatch.setattr(report, "connect_logic", lambda: _Ctx(conn))
    out = tmp_path / "report.json"
    assert report.main(["--as-of", "end", "--out", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["exceptions_open"] == EXPECTED_TOTAL
    assert payload["as_of"] == "end"
    assert payload["open_po_groups"] > 0
    assert payload["conformance_violations"]["D2"] == 3
