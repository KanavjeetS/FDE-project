"""Supplier risk and priority on the scratch fixture (Phase 4, task 4.17; PHASE_4_PLAN 3.12, 7.1,
L26). Live, CT_LOGIC_SCRATCH=1; the scratch copy is rolled back after each test.

S4 is the LAPSED legal entity of section 8.1, so its lei_status factor is 6 (weight 6, factor 1).
Every snapshot's contributions sum to its score; a second run at the same clock changes no supplier.
The inbox is checked against its definition: one row per PO that has an OPEN or ASSIGNED exception,
with group_priority equal to the sum of the member priorities.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic import config, priority, risk
from ct_logic.types import END_OF_TIME, RunContext

from .spec_support import Conn, live_ctx, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
LOADED_AT = datetime(2026, 12, 13, tzinfo=UTC)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _run(conn: Conn, ctx: RunContext) -> dict[str, int]:
    cfg, _ = config.load()
    return risk.run(conn, ctx, cfg, loaded_at=LOADED_AT)


def _ctx() -> RunContext:
    return live_ctx(END_OF_TIME)


def test_the_lapsed_legal_entity_of_s4_contributes_six(logic_conn: Conn) -> None:
    ctx = _ctx()
    _run(logic_conn, ctx)
    row = logic_conn.execute(
        "SELECT contributions ->> 'lei_status' FROM feat.supplier_risk "
        "WHERE as_of = %s AND supplier_id = 'sup.bpi.S4'",
        (ctx.as_of,),
    ).fetchone()
    assert row is not None
    assert row[0] == "6.00"


def test_every_snapshot_sums_to_its_score(logic_conn: Conn) -> None:
    ctx = _ctx()
    _run(logic_conn, ctx)
    rows = logic_conn.execute(
        "SELECT supplier_id, score, contributions FROM feat.supplier_risk WHERE as_of = %s",
        (ctx.as_of,),
    ).fetchall()
    assert rows
    for _, score, contributions in rows:
        total = sum((Decimal(value) for value in contributions.values()), Decimal(0))
        assert total == Decimal(score)
        assert Decimal(0) <= Decimal(score) <= Decimal(100)


def test_a_second_run_at_the_same_clock_changes_no_supplier(logic_conn: Conn) -> None:
    ctx = _ctx()
    _run(logic_conn, ctx)
    counts = _run(logic_conn, ctx)
    assert counts["snapshots_written"] == 0
    assert counts["suppliers_changed"] == 0


def test_a_changed_score_is_written_with_its_ont_hash(logic_conn: Conn) -> None:
    ctx = _ctx()
    _run(logic_conn, ctx)
    row = logic_conn.execute(
        "SELECT s.risk_score, s._ont_hash, f.score FROM ont.supplier AS s "
        "JOIN feat.supplier_risk AS f ON f.supplier_id = s.id AND f.as_of = %s "
        "WHERE s.id = 'sup.bpi.S4'",
        (ctx.as_of,),
    ).fetchone()
    assert row is not None
    assert Decimal(row[0]) == Decimal(row[2])
    assert _HEX64.match(str(row[1]))


def test_the_inbox_is_one_row_per_po_with_the_sum_of_its_priorities(logic_conn: Conn) -> None:
    ctx = _ctx()
    cfg, _ = config.load()
    priority.update(logic_conn, ctx, cfg)
    mismatches: Any = logic_conn.execute(
        "SELECT count(*) FROM ops.inbox_po AS i "
        "FULL JOIN (SELECT d.po_id, sum(d.priority) AS total FROM ops.exception_detail AS d "
        "  JOIN ont.exception AS e ON e.id = d.exception_id "
        "  WHERE e.status IN ('OPEN', 'ASSIGNED') AND d.po_id IS NOT NULL "
        "  GROUP BY d.po_id) AS g ON g.po_id = i.po_id "
        "WHERE i.po_id IS NULL OR g.po_id IS NULL OR i.group_priority <> g.total"
    ).fetchone()[0]
    assert mismatches == 0
