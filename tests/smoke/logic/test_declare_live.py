"""Declare checks on the scratch fixture (Phase 4, task 4.10; PHASE_4_PLAN sections 3.11, 8.3).

Live, CT_LOGIC_SCRATCH=1. Each test runs on the logic_conn transaction, which is rolled back at the
end, so the feat.conformance_violation rows of one test never leak into the next.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import psycopg

from ct_logic import config, declare
from ct_logic.types import END_OF_TIME, RunContext

Conn = psycopg.Connection[tuple[object, ...]]

# PHASE_4_PLAN section 8.3: "D2: R2-A, R2-B, R2-C. D6: R7-D. Nothing else (BPI items only)."
EXPECTED_AT_END = {
    ("poi.bpi.R2-A", "D2"),
    ("poi.bpi.R2-B", "D2"),
    ("poi.bpi.R2-C", "D2"),
    ("poi.bpi.R7-D", "D6"),
}


def _ctx(as_of: datetime, run_id: str = "logic-20261214T090000Z") -> RunContext:
    _, activities = config.load()
    return RunContext(
        run_id=run_id,
        as_of=as_of,
        reference_time=as_of,
        tolerance_cents=100,
        dup_amount_rel=Decimal("0.005"),
        dup_window_days=30,
        dup_trigram_min=Decimal("0.8"),
        split_window_days=7,
        resolve_entities=True,
        activities=dict(activities),
    )


def _violations(conn: Conn) -> set[tuple[str, str]]:
    rows = conn.execute("SELECT item_id, check_id FROM feat.conformance_violation").fetchall()
    return {(str(row[0]), str(row[1])) for row in rows}


def test_the_end_run_reports_exactly_the_violations_of_section_8_3(logic_conn: Conn) -> None:
    counts = declare.run(logic_conn, _ctx(END_OF_TIME))
    assert _violations(logic_conn) == EXPECTED_AT_END
    assert counts == {"D1": 0, "D2": 3, "D3": 0, "D4": 0, "D5": 0, "D6": 1, "D7": 0}


def test_the_evidence_names_the_offending_events(logic_conn: Conn) -> None:
    declare.run(logic_conn, _ctx(END_OF_TIME))
    row = logic_conn.execute(
        "SELECT evidence, as_of, run_id FROM feat.conformance_violation "
        "WHERE item_id = %s AND check_id = %s",
        ("poi.bpi.R2-A", "D2"),
    ).fetchone()
    assert row is not None
    evidence, as_of, run_id = row
    assert isinstance(evidence, dict)
    assert evidence["clear_at"] == "2018-04-05T10:00:00Z"
    assert as_of == END_OF_TIME
    assert run_id == "logic-20261214T090000Z"


def test_a_second_run_leaves_the_same_rows(logic_conn: Conn) -> None:
    first = declare.run(logic_conn, _ctx(END_OF_TIME))
    before = logic_conn.execute(
        "SELECT item_id, check_id, evidence FROM feat.conformance_violation ORDER BY 1, 2"
    ).fetchall()
    second = declare.run(logic_conn, _ctx(END_OF_TIME, run_id="logic-20261214T090100Z"))
    after = logic_conn.execute(
        "SELECT item_id, check_id, evidence FROM feat.conformance_violation ORDER BY 1, 2"
    ).fetchall()
    assert second == first
    assert after == before


def test_rows_of_a_previous_run_are_replaced_not_added(logic_conn: Conn) -> None:
    logic_conn.execute(
        "INSERT INTO feat.conformance_violation (item_id, check_id, as_of, run_id, evidence) "
        "VALUES ('poi.bpi.R1-A', 'D3', %s, 'logic-old', '{}'::jsonb)",
        (END_OF_TIME,),
    )
    declare.run(logic_conn, _ctx(END_OF_TIME))
    assert _violations(logic_conn) == EXPECTED_AT_END
    count = logic_conn.execute("SELECT count(*) FROM feat.conformance_violation").fetchone()
    assert count is not None and count[0] == len(EXPECTED_AT_END)


def test_only_events_visible_at_as_of_count(logic_conn: Conn) -> None:
    # Before the R2-A payment (2018-04-05) and the R7-D requisition (2018-08-04) nothing fires
    # for those items. Items created after the clock have no visible po_create, so D1 fires.
    as_of = datetime(2018, 4, 4, 23, 59, 59, tzinfo=UTC)
    counts = declare.run(logic_conn, _ctx(as_of))
    violations = _violations(logic_conn)
    assert ("poi.bpi.R2-A", "D2") not in violations
    assert ("poi.bpi.R7-D", "D6") not in violations
    assert ("poi.bpi.R4-A", "D1") in violations  # R4-A is created 2018-06-13
    assert counts["D1"] == sum(1 for _, check in violations if check == "D1")
