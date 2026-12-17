"""The exception writer's pure parts (Phase 4, task 4.9; PHASE_4_PLAN section 6.2). No database."""

from __future__ import annotations

from decimal import Decimal
from typing import Final

import pytest

from ct_logic.exceptions import (
    ExcCounts,
    exception_id,
    feature_classes,
    relies_on_synthetic,
    select_winners,
    subject_columns,
    transition,
)
from ct_logic.types import Candidate, Decision, Fired


def _candidate(
    *,
    rule_id: str = "R1",
    subject_type: str = "po_item",
    subject_key: str = "poi.bpi.R1-C",
    features: dict[str, object] | None = None,
    sources: dict[str, tuple[str, str]] | None = None,
    rank: tuple[str, ...] = (),
) -> Candidate:
    return Candidate(
        rule_id=rule_id,  # type: ignore[arg-type]
        subject_type=subject_type,  # type: ignore[arg-type]
        subject_key=subject_key,
        item_id=subject_key if subject_type == "po_item" else None,
        po_id=None,
        supplier_id=None,
        inputs={},
        features=features if features is not None else {"gap_eur": Decimal("200.00")},
        feature_sources=sources if sources is not None else {"gap_eur": ("invoice", "amount_eur")},
        evidence={},
        evidence_at=None,
        value_at_risk_eur=Decimal("200.00"),
        recommended_action=None,
        recommended_target=None,
        rank=rank,
    )


def _fired(severity: str, rank: tuple[str, ...] = (), rule_id: str = "R1") -> Fired:
    return Fired(
        candidate=_candidate(rule_id=rule_id, rank=rank),
        decision=Decision(fire=True, severity=severity, reason="GAP"),  # type: ignore[arg-type]
        rule_version="R1-1+ab12cd34",
    )


# -- select_winners -----------------------------------------------------------------------------


def test_select_winners_keeps_high_over_medium() -> None:
    winners = select_winners([_fired("MEDIUM"), _fired("HIGH")])
    assert [w.decision.severity for w in winners] == ["HIGH"]


def test_select_winners_breaks_a_severity_tie_by_the_smaller_rank() -> None:
    winners = select_winners([_fired("LOW", ("b",)), _fired("LOW", ("a",))])
    assert len(winners) == 1
    assert winners[0].candidate.rank == ("a",)


def test_select_winners_keeps_one_winner_per_rule_and_subject() -> None:
    winners = select_winners([_fired("LOW"), _fired("HIGH", rule_id="R7")])
    assert sorted(w.candidate.rule_id for w in winners) == ["R1", "R7"]


def test_select_winners_output_is_sorted_by_rule_and_subject() -> None:
    fired = [
        _fired("LOW", rule_id="R7"),
        _fired("LOW", rule_id="R1"),
    ]
    assert [w.candidate.rule_id for w in select_winners(fired)] == ["R1", "R7"]


def test_select_winners_of_nothing_is_empty() -> None:
    assert select_winners([]) == []


# -- transition: one case per row of the table in section 6.2 ------------------------------------

TRANSITION_CASES: Final = [
    # current, resolved_by, has_detail, fires, changed -> (new status, event)
    (None, None, False, True, False, ("OPEN", "OPENED")),
    (None, None, False, False, False, (None, None)),
    ("OPEN", None, True, True, True, ("OPEN", "UPDATED")),
    ("OPEN", None, True, True, False, ("OPEN", None)),
    ("ASSIGNED", None, True, True, True, ("ASSIGNED", "UPDATED")),
    ("SNOOZED", None, True, True, False, ("SNOOZED", None)),
    ("OPEN", None, False, True, False, ("OPEN", "UPDATED")),  # loader DQ1 row adopted
    ("DISMISSED", None, True, True, True, ("DISMISSED", "UPDATED")),
    ("DISMISSED", None, True, True, False, ("DISMISSED", None)),
    ("RESOLVED", "user", True, True, True, ("RESOLVED", "UPDATED")),
    ("RESOLVED", "user", True, True, False, ("RESOLVED", None)),
    ("RESOLVED", "engine", True, True, False, ("OPEN", "REOPENED")),
    ("RESOLVED", None, False, True, False, ("OPEN", "REOPENED")),
    ("OPEN", None, True, False, False, ("RESOLVED", "RESOLVED")),
    ("ASSIGNED", None, True, False, False, ("RESOLVED", "RESOLVED")),
    ("SNOOZED", None, True, False, False, ("RESOLVED", "RESOLVED")),
    ("OPEN", None, False, False, False, ("RESOLVED", "RESOLVED")),
    ("DISMISSED", None, True, False, False, ("DISMISSED", None)),
    ("RESOLVED", "user", True, False, False, ("RESOLVED", None)),
    ("RESOLVED", "engine", True, False, False, ("RESOLVED", None)),
]


@pytest.mark.parametrize(
    ("current", "resolved_by", "has_detail", "fires", "changed", "expected"),
    TRANSITION_CASES,
)
def test_transition_follows_the_table(
    current: str | None,
    resolved_by: str | None,
    has_detail: bool,
    fires: bool,
    changed: bool,
    expected: tuple[str | None, str | None],
) -> None:
    assert transition(current, resolved_by, has_detail, fires, changed) == expected


# -- identifiers and subject columns ----------------------------------------------------------


def test_exception_id_is_the_lower_rule_and_the_subject_key() -> None:
    assert exception_id("DQ1", "inv.sim.FXI9.SIM-R1") == "exc.dq1.inv.sim.FXI9.SIM-R1"


@pytest.mark.parametrize(
    ("subject_type", "column"),
    [("invoice", "invoice_id"), ("po_item", "po_item_id"), ("purchase_order", "purchase_order_id")],
)
def test_subject_columns_set_exactly_one_column(subject_type: str, column: str) -> None:
    columns = subject_columns(subject_type, "x.y.z")
    assert columns[column] == "x.y.z"
    assert sum(value is not None for value in columns.values()) == 1
    assert set(columns) == {"invoice_id", "po_item_id", "purchase_order_id"}


def test_subject_columns_refuse_an_unknown_subject_type() -> None:
    with pytest.raises(ValueError, match="supplier"):
        subject_columns("supplier", "sup.bpi.S1")


# -- feature classes ----------------------------------------------------------------------------


def test_feature_classes_map_each_feature_to_its_catalog_class() -> None:
    cand = _candidate(
        features={"approval_limit_eur": Decimal("10000.00"), "grand_total_eur": Decimal("1")},
        sources={
            "approval_limit_eur": ("employee", "approval_limit_eur"),
            "grand_total_eur": ("purchase_order", "grand_total_eur"),
        },
    )
    classes = {
        ("employee", "approval_limit_eur"): "synthetic",
        ("purchase_order", "grand_total_eur"): "derived",
    }
    mapped = feature_classes(cand, classes)
    assert mapped == {"approval_limit_eur": "synthetic", "grand_total_eur": "derived"}
    assert relies_on_synthetic(mapped) is True


def test_relies_on_synthetic_is_false_for_observed_and_derived_only() -> None:
    assert relies_on_synthetic({"amount_eur": "observed", "gap": "derived"}) is False


def test_relies_on_synthetic_counts_assigned_for_teaching() -> None:
    assert relies_on_synthetic({"legal_entity_id": "assigned_for_teaching"}) is True


def test_feature_classes_name_the_column_with_no_catalog_row() -> None:
    cand = _candidate(
        features={"approval_limit_eur": Decimal("1")},
        sources={"approval_limit_eur": ("employee", "no_such_column")},
    )
    with pytest.raises(ValueError, match=r"employee.no_such_column"):
        feature_classes(cand, {("employee", "approval_limit_eur"): "synthetic"})


def test_feature_classes_refuse_a_feature_with_no_source() -> None:
    cand = _candidate(features={"gap_eur": Decimal("1")}, sources={})
    with pytest.raises(ValueError, match="gap_eur"):
        feature_classes(cand, {})


def test_exc_counts_is_a_frozen_record() -> None:
    counts = ExcCounts(fired=1, opened=1, updated=0, resolved=0, reopened=0, unchanged=0)
    with pytest.raises(AttributeError):
        counts.fired = 2  # type: ignore[misc]
