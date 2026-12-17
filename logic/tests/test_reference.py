"""The Python twin of the nine decision tables (Phase 4, task 4.5; PHASE_4_PLAN §3, L13).

The expected values below come from the §3 tables and the boundary list of §7.1 (4.4), written
inline. This file does not read the JSON decision tables.
"""

from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.types import Decision

THREE_WAY = "THREE_WAY_INV_AFTER_GR"

NEUTRAL: dict[str, dict[str, Any]] = {
    "R1": {
        "flow_type": THREE_WAY,
        "n_inv": 1,
        "n_gr": 1,
        "missing_goods_rule": False,
        "abs_gap_cents": 500,
        "excess_cents": 400,
    },
    "R2": {
        "clear_visible": True,
        "flow_type": THREE_WAY,
        "is_service": False,
        "clear_before_gr": True,
        "value_cents": 500,
    },
    "R3": {
        "basis": "SUPPLIER",
        "resolve_entities": True,
        "number_exact": True,
        "amount_exact": True,
    },
    "R4": {"c_visible": True, "evidence_before_c": True, "evidence_ts_ok": True, "days_before": 0},
    "R5": {
        "approver_missing": False,
        "approver_system": False,
        "over_cents": 0,
        "split_pair": False,
    },
    "R6": {"excess_cents": 400, "max_impact_cents": 500},
    "R7": {"c_visible": True, "pr_state": "OK"},
    "R8": {"late_days": 0},
    "DQ1": {"kind": "EVENT_TS", "worst_quality": ""},
}


def _case(rule: str, **changes: Any) -> dict[str, Any]:
    inputs = dict(NEUTRAL[rule])
    inputs.update(changes)
    return inputs


CASES: list[tuple[str, dict[str, Any], tuple[bool, str, str]]] = [
    # R1 three-way match (§3.2)
    ("R1", _case("R1", abs_gap_cents=100, excess_cents=0), (False, "NONE", "WITHIN_TOLERANCE")),
    ("R1", _case("R1", abs_gap_cents=101, excess_cents=1), (True, "LOW", "GAP")),
    ("R1", _case("R1", abs_gap_cents=9999, excess_cents=9899), (True, "LOW", "GAP")),
    ("R1", _case("R1", abs_gap_cents=10000, excess_cents=9900), (True, "MEDIUM", "GAP")),
    ("R1", _case("R1", abs_gap_cents=99999, excess_cents=99899), (True, "MEDIUM", "GAP")),
    ("R1", _case("R1", abs_gap_cents=100000, excess_cents=99900), (True, "HIGH", "GAP")),
    (
        "R1",
        _case("R1", flow_type="TWO_WAY", abs_gap_cents=5000000, excess_cents=4999900),
        (False, "NONE", "SKIPPED_FLOW"),
    ),
    (
        "R1",
        _case("R1", flow_type="CONSIGNMENT", abs_gap_cents=5000000, excess_cents=4999900),
        (False, "NONE", "SKIPPED_FLOW"),
    ),
    ("R1", _case("R1", n_gr=0, missing_goods_rule=True), (True, "HIGH", "MISSING_GOODS")),
    ("R1", _case("R1", n_gr=0, missing_goods_rule=False), (False, "NONE", "AWAITING_GR")),
    ("R1", _case("R1", n_inv=0), (False, "NONE", "NO_INVOICE")),
    # R2 paid or unblocked before receipt (§3.3)
    ("R2", _case("R2", clear_visible=False), (False, "NONE", "NO_CLEARING")),
    ("R2", _case("R2", value_cents=99999), (True, "LOW", "PAID_BEFORE_GR")),
    ("R2", _case("R2", value_cents=100000), (True, "MEDIUM", "PAID_BEFORE_GR")),
    ("R2", _case("R2", value_cents=1000000), (True, "HIGH", "PAID_BEFORE_GR")),
    ("R2", _case("R2", is_service=True), (False, "NONE", "SERVICE_ITEM")),
    ("R2", _case("R2", clear_before_gr=False), (False, "NONE", "RECEIPT_FIRST")),
    ("R2", _case("R2", flow_type="CONSIGNMENT"), (False, "NONE", "SKIPPED_FLOW")),
    # R3 duplicate invoice (§3.4)
    ("R3", _case("R3"), (True, "HIGH", "EXACT")),
    ("R3", _case("R3", number_exact=False), (True, "MEDIUM", "FUZZY")),
    ("R3", _case("R3", amount_exact=False), (True, "MEDIUM", "FUZZY")),
    (
        "R3",
        _case("R3", basis="ENTITY", resolve_entities=False),
        (False, "NONE", "ENTITY_NOT_RESOLVED"),
    ),
    ("R3", _case("R3", basis="ENTITY", resolve_entities=True), (True, "HIGH", "EXACT")),
    # R4 PO after invoice (§3.5)
    ("R4", _case("R4", days_before=0), (True, "LOW", "INVOICE_BEFORE_PO")),
    ("R4", _case("R4", days_before=6), (True, "LOW", "INVOICE_BEFORE_PO")),
    ("R4", _case("R4", days_before=7), (True, "MEDIUM", "INVOICE_BEFORE_PO")),
    ("R4", _case("R4", days_before=29), (True, "MEDIUM", "INVOICE_BEFORE_PO")),
    ("R4", _case("R4", days_before=30), (True, "HIGH", "INVOICE_BEFORE_PO")),
    ("R4", _case("R4", evidence_ts_ok=False), (False, "NONE", "ROUTED_TO_DQ1")),
    ("R4", _case("R4", evidence_before_c=False), (False, "NONE", "PO_FIRST")),
    ("R4", _case("R4", c_visible=False), (False, "NONE", "PO_NOT_YET")),
    # R5 approval limit (§3.6)
    ("R5", _case("R5", over_cents=1), (True, "LOW", "OVER_LIMIT")),
    ("R5", _case("R5", over_cents=0), (False, "NONE", "WITHIN_LIMIT")),
    ("R5", _case("R5", over_cents=99999), (True, "LOW", "OVER_LIMIT")),
    ("R5", _case("R5", over_cents=100000), (True, "MEDIUM", "OVER_LIMIT")),
    ("R5", _case("R5", over_cents=1000000), (True, "HIGH", "OVER_LIMIT")),
    ("R5", _case("R5", approver_missing=True), (True, "HIGH", "NO_APPROVER")),
    ("R5", _case("R5", approver_system=True), (True, "HIGH", "SYSTEM_APPROVER")),
    ("R5", _case("R5", over_cents=0, split_pair=True), (True, "MEDIUM", "SPLIT")),
    ("R5", _case("R5", over_cents=1, split_pair=True), (True, "LOW", "OVER_LIMIT")),
    # R6 price raised after approval (§3.7)
    ("R6", _case("R6", max_impact_cents=100, excess_cents=0), (False, "NONE", "WITHIN_TOLERANCE")),
    (
        "R6",
        _case("R6", max_impact_cents=101, excess_cents=1),
        (True, "LOW", "PRICE_UP_AFTER_APPROVAL"),
    ),
    (
        "R6",
        _case("R6", max_impact_cents=10000, excess_cents=9900),
        (True, "MEDIUM", "PRICE_UP_AFTER_APPROVAL"),
    ),
    (
        "R6",
        _case("R6", max_impact_cents=100000, excess_cents=99900),
        (True, "HIGH", "PRICE_UP_AFTER_APPROVAL"),
    ),
    (
        "R6",
        _case("R6", max_impact_cents=-500, excess_cents=-600),
        (False, "NONE", "WITHIN_TOLERANCE"),
    ),
    # R7 requisition (§3.8)
    ("R7", _case("R7", pr_state="OK"), (False, "NONE", "APPROVED_REQUISITION")),
    ("R7", _case("R7", pr_state="REJECTED"), (True, "HIGH", "REJECTED")),
    ("R7", _case("R7", pr_state="AFTER_PO"), (True, "MEDIUM", "CREATED_AFTER_PO")),
    ("R7", _case("R7", pr_state="NOT_APPROVED"), (True, "MEDIUM", "NOT_APPROVED")),
    ("R7", _case("R7", pr_state="NONE"), (True, "LOW", "NO_REQUISITION")),
    ("R7", _case("R7", pr_state="FOO"), (False, "NONE", "UNKNOWN_STATE")),
    ("R7", _case("R7", c_visible=False), (False, "NONE", "PO_NOT_YET")),
    # R8 paid after the due date (§3.9)
    ("R8", _case("R8", late_days=-3), (False, "NONE", "ON_TIME")),
    ("R8", _case("R8", late_days=0), (False, "NONE", "ON_TIME")),
    ("R8", _case("R8", late_days=1), (True, "LOW", "PAID_LATE")),
    ("R8", _case("R8", late_days=6), (True, "LOW", "PAID_LATE")),
    ("R8", _case("R8", late_days=7), (True, "MEDIUM", "PAID_LATE")),
    ("R8", _case("R8", late_days=29), (True, "MEDIUM", "PAID_LATE")),
    ("R8", _case("R8", late_days=30), (True, "HIGH", "PAID_LATE")),
    # DQ1 data quality (§3.10)
    ("DQ1", _case("DQ1", kind="REUSED_ID"), (True, "MEDIUM", "REUSED_SOURCE_ID")),
    ("DQ1", _case("DQ1", worst_quality="PRE_2018"), (True, "LOW", "TS_PRE_2018")),
    ("DQ1", _case("DQ1", worst_quality="FUTURE"), (True, "LOW", "TS_FUTURE")),
    ("DQ1", _case("DQ1", worst_quality="TIED"), (True, "LOW", "TS_TIED")),
    ("DQ1", _case("DQ1"), (False, "NONE", "OK")),
]


@pytest.mark.parametrize(("rule", "inputs", "expected"), CASES)
def test_twin_matches_the_tables(
    rule: str, inputs: dict[str, Any], expected: tuple[bool, str, str]
) -> None:
    decision = ReferenceEngine().decide(rule, inputs)
    assert decision == Decision(fire=expected[0], severity=expected[1], reason=expected[2])


def test_the_engine_is_named_reference() -> None:
    assert ReferenceEngine.name == "reference"


def test_a_missing_input_key_is_a_key_error_naming_it() -> None:
    inputs = dict(NEUTRAL["R8"])
    del inputs["late_days"]
    with pytest.raises(KeyError, match="late_days"):
        ReferenceEngine().decide("R8", inputs)


def test_a_missing_key_of_an_earlier_branch_is_still_reported() -> None:
    inputs = dict(NEUTRAL["R1"])
    del inputs["excess_cents"]
    with pytest.raises(KeyError, match="excess_cents"):
        ReferenceEngine().decide("R1", inputs)


def test_an_unknown_rule_is_a_key_error() -> None:
    with pytest.raises(KeyError):
        ReferenceEngine().decide("R9", {})


def test_a_boolean_is_not_an_integer_input() -> None:
    with pytest.raises(TypeError, match="late_days"):
        ReferenceEngine().decide("R8", {"late_days": True})


def test_a_text_is_not_an_integer_input() -> None:
    with pytest.raises(TypeError, match="late_days"):
        ReferenceEngine().decide("R8", {"late_days": "1"})


def test_a_number_is_not_a_boolean_input() -> None:
    with pytest.raises(TypeError, match="missing_goods_rule"):
        ReferenceEngine().decide("R1", _case("R1", missing_goods_rule=1))


def test_the_same_input_gives_the_same_decision() -> None:
    engine = ReferenceEngine()
    first = engine.decide("R5", _case("R5", over_cents=100000))
    second = engine.decide("R5", _case("R5", over_cents=100000))
    assert first == second
