"""Tests for ct_dataplane.catalog: the provenance catalog rules from docs/DESIGN.md section 4.

Behaviour under test: every ontology column needs one ont.property row, and provenance is one
of five classes. Existing tests for this module: none (new module in Phase 0).
"""

from __future__ import annotations

import pytest

from ct_dataplane.catalog import PROVENANCE_CLASSES, is_provenance_class, missing_catalog_rows


def test_provenance_classes_are_the_five_from_the_design() -> None:
    assert (
        frozenset({"observed", "derived", "assigned_for_teaching", "synthetic", "planted"})
        == PROVENANCE_CLASSES
    )


@pytest.mark.parametrize("value", sorted(PROVENANCE_CLASSES))
def test_each_design_class_is_accepted(value: str) -> None:
    assert is_provenance_class(value)


@pytest.mark.parametrize("value", ["", "Observed", "imported", "assigned"])
def test_other_values_are_rejected(value: str) -> None:
    assert not is_provenance_class(value)


def test_reports_a_column_without_a_catalog_row() -> None:
    columns = [("supplier", "name"), ("supplier", "lei"), ("po_item", "net_value_eur")]
    catalog = [("supplier", "name"), ("po_item", "net_value_eur")]
    assert missing_catalog_rows(columns, catalog) == [("supplier", "lei")]


def test_no_missing_rows_when_the_catalog_covers_every_column() -> None:
    columns = [("supplier", "name")]
    assert missing_catalog_rows(columns, [("supplier", "name")]) == []


def test_catalog_rows_for_columns_that_do_not_exist_are_not_an_error() -> None:
    assert missing_catalog_rows([], [("supplier", "retired_column")]) == []


def test_result_is_sorted_and_free_of_duplicates() -> None:
    columns = [("po", "b"), ("po", "a"), ("po", "a"), ("ap", "z")]
    assert missing_catalog_rows(columns, []) == [("ap", "z"), ("po", "a"), ("po", "b")]
