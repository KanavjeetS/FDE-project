"""Gate 4, G4.5: the simulated P2P log exercises the rules (PHASE_4_PLAN section 9.1; task 4.21).

The held orders are defined by the loader itself (ct_loader.sim_p2p: ANSWER_PREFIX and the
HOLD tolerance), so this test and the loader's answers cannot disagree. Read only.
Needs: make sim, make build-ont, then make gate4 (the exception rows and the DQ1 adoption).
"""

from __future__ import annotations

from typing import Any

import pytest

from ct_loader.sim_p2p import ANSWER_PREFIX, HOLD_TOLERANCE_EUR
from gate4.gate4_support import (
    Conn,
    one,
    require_end_run,
    require_table,
    rows,
    sim_loaded,
)

HELD: dict[str, Any] = {"tolerance": HOLD_TOLERANCE_EUR}
HELD_ORDERS_SQL = ANSWER_PREFIX + "SELECT count(*) FILTER (WHERE is_held) FROM held"  # noqa: S608
# The items of the held orders' simulated invoices (one PoItem per order, ONTOLOGY section 6).
HELD_ITEMS_SQL = (
    ANSWER_PREFIX  # noqa: S608
    + "SELECT DISTINCT i.po_item_id FROM held AS h "
    "JOIN ont.po_item AS pi ON pi.purchase_order_id = h.po_id "
    "JOIN ont.invoice AS i ON i.po_item_id = pi.id "
    "WHERE h.is_held AND i._src_system = 'sim' ORDER BY 1"
)
ACTIVE_R1_ITEMS_SQL = (
    "SELECT DISTINCT d.item_id, d.reason FROM ops.exception_detail AS d "
    "JOIN ont.exception AS e ON e.id = d.exception_id "
    "WHERE d.rule_id = 'R1' AND e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED') "
    "AND d.item_id IN (SELECT id FROM ont.po_item WHERE _src_system = 'sim') ORDER BY 1"
)
ACTIVE_R8_SIM_SQL = (
    "SELECT count(*) FROM ops.exception_detail AS d "
    "JOIN ont.exception AS e ON e.id = d.exception_id "
    "WHERE d.rule_id = 'R8' AND e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED') "
    "AND d.subject_type = 'invoice' "
    "AND d.subject_key IN (SELECT id FROM ont.invoice WHERE _src_system = 'sim')"
)
# The loader wrote 83 DQ1 rows for reused simulated invoice numbers (ONTOLOGY section 6).
DQ1_SIM_SQL = (
    "SELECT e.id, e.status, e.rule_version, d.subject_key FROM ops.exception_detail AS d "
    "JOIN ont.exception AS e ON e.id = d.exception_id "
    "WHERE d.rule_id = 'DQ1' AND d.subject_type = 'invoice' "
    "AND d.subject_key IN (SELECT id FROM ont.invoice WHERE _src_system = 'sim') ORDER BY 1"
)
DQ1_DUPLICATE_SQL = (
    "SELECT d.subject_key, count(*) FROM ops.exception_detail AS d "
    "WHERE d.rule_id = 'DQ1' AND d.subject_type = 'invoice' "
    "GROUP BY d.subject_key HAVING count(*) > 1"
)
LOADER_DQ1_ROWS: int = 83
HELD_ORDERS: int = 67


@pytest.fixture
def sim_data(owner: Conn) -> Conn:
    """The simulated log in ont (needs make sim and make build-ont, not the engine run)."""
    if not sim_loaded(owner):
        pytest.skip("the simulated log is not in ont: run make sim, then make build-ont")
    return owner


@pytest.fixture
def sim(sim_data: Conn) -> Conn:
    """The simulated log and the engine's exceptions at the end of the data (make gate4)."""
    require_table(sim_data, "ops.exception_detail", "make db-migrate")
    require_end_run(sim_data)
    return sim_data


def test_g4_5_the_loader_holds_67_orders(sim_data: Conn) -> None:
    """G4.5 sanity: the loader's own definition of HOLD still gives the 67 held orders."""
    assert one(sim_data, HELD_ORDERS_SQL, HELD) == HELD_ORDERS


def test_g4_5_r1_fires_on_exactly_the_items_of_the_hold_invoices(sim: Conn) -> None:
    """G4.5 passes when: "sim R1 fired item set = the items of the loader's 67 HOLD invoices"."""
    expected = {row[0] for row in rows(sim, HELD_ITEMS_SQL, HELD)}
    fired = {row[0] for row in rows(sim, ACTIVE_R1_ITEMS_SQL)}
    assert fired == expected, (
        f"R1 items: {len(fired)} fired, {len(expected)} expected; "
        f"missing {len(expected - fired)}, extra {len(fired - expected)}"
    )


def test_g4_5_r1_reasons_on_the_sim_items_are_missing_goods_or_gap(sim: Conn) -> None:
    """G4.5 passes when: the sim R1 holds are MISSING_GOODS or GAP (ONTOLOGY section 6)."""
    reasons = {str(row[1]) for row in rows(sim, ACTIVE_R1_ITEMS_SQL)}
    assert reasons <= {"MISSING_GOODS", "GAP"}, f"unexpected R1 reasons: {sorted(reasons)}"


def test_g4_5_r8_fires_nothing_on_the_sim_invoices(sim: Conn) -> None:
    """G4.5 passes when: "sim R8 fires 0" (no active R8 exception on a simulated invoice)."""
    assert one(sim, ACTIVE_R8_SIM_SQL) == 0


def test_g4_5_the_83_loader_dq1_rows_are_adopted_as_open(sim: Conn) -> None:
    """G4.5 passes when: "the 83 loader DQ1 rows adopted (status OPEN, rule_version DQ1-...)"."""
    found = rows(sim, DQ1_SIM_SQL)
    assert len(found) == LOADER_DQ1_ROWS, f"{len(found)} DQ1 rows, expected {LOADER_DQ1_ROWS}"
    not_open = [row[0] for row in found if row[1] != "OPEN"]
    assert not_open == [], f"{len(not_open)} DQ1 rows are not OPEN"
    unadopted = [row[0] for row in found if not str(row[2]).startswith("DQ1-")]
    assert unadopted == [], f"{len(unadopted)} DQ1 rows carry no engine rule_version"


def test_g4_5_no_duplicate_dq1_subject(sim: Conn) -> None:
    """G4.5 passes when: "0 duplicates" (one DQ1 exception per simulated invoice)."""
    assert rows(sim, DQ1_DUPLICATE_SQL) == []
