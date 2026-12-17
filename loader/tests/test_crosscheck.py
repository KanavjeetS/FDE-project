"""Unit tests for the XES <-> OCEL cross-check (Phase 3, task 3.6; gate G3.2).

Only the comparison functions are tested here: they take counts and sets, so no database is
needed. The SQL that feeds them is exercised by the real run (make target crosscheck).
"""

from __future__ import annotations

from ct_loader.crosscheck import (
    Difference,
    activity_differences,
    event_total_difference,
    item_differences,
)


def test_equal_activity_counts_give_no_difference() -> None:
    assert activity_differences({"A": 2, "B": 1}, {"A": 2, "B": 1}) == []


def test_activity_differences_sorted_and_both_sides_shown() -> None:
    found = activity_differences({"A": 2, "B": 1}, {"A": 2, "B": 3, "C": 1})
    assert found == [
        Difference(kind="activity_count", subject="B", xes=1, ocel=3),
        Difference(kind="activity_count", subject="C", xes=0, ocel=1),
    ]


def test_activity_only_in_xes_is_a_difference() -> None:
    found = activity_differences({"A": 2, "Z": 4}, {"A": 2})
    assert found == [Difference(kind="activity_count", subject="Z", xes=4, ocel=0)]


def test_event_total_equal_gives_nothing() -> None:
    assert event_total_difference(11, 11) == []


def test_event_total_difference_is_reported() -> None:
    assert event_total_difference(11, 10) == [
        Difference(kind="event_count", subject="all", xes=11, ocel=10)
    ]


def test_item_with_one_case_id_that_exists_is_clean() -> None:
    items = {"3000001": frozenset({"4500000001_00010"})}
    assert item_differences(items, {"4500000001_00010"}) == []


def test_item_with_two_case_ids_is_a_difference() -> None:
    items = {"3000001": frozenset({"A", "B"})}
    assert item_differences(items, {"A", "B"}) == [
        Difference(kind="item_multiple_cases", subject="3000001", xes=None, ocel=2)
    ]


def test_item_without_any_case_id_is_a_difference() -> None:
    items = {"3000001": frozenset({None}), "3000002": frozenset({"A"})}
    assert item_differences(items, {"A"}) == [
        Difference(kind="item_without_case_id", subject="3000001", xes=None, ocel=None)
    ]


def test_item_whose_case_id_is_not_in_xes_is_a_difference() -> None:
    items = {"3000001": frozenset({"Q"}), "3000002": frozenset({"A"})}
    assert item_differences(items, {"A"}) == [
        Difference(kind="item_without_xes_case", subject="3000001", xes=None, ocel=None)
    ]


def test_xes_case_without_an_ocel_item_is_a_difference() -> None:
    items = {"3000001": frozenset({"A"})}
    assert item_differences(items, {"A", "B"}) == [
        Difference(kind="xes_case_without_item", subject="B", xes=None, ocel=None)
    ]
