"""Task 8.5: the rule-based router and the named metric catalog (PHASE_8_PLAN D8).

Pure: no database and no model. The router never produces SQL; it picks a named metric, and the
metric catalog turns that name and its parameters into a fixed, parameterised SELECT.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ct_knowledge.metrics import CATALOG_PATH, Metric, MetricError, build, load_catalog
from ct_knowledge.router import Route, route

CATALOG = load_catalog()


# Router --------------------------------------------------------------------------------------


def test_aggregate_on_hold_question_with_a_supplier_code_is_sql() -> None:
    result = route("What is the total value of invoices on hold for vendorID_0042?")
    assert result.kind == "sql"
    assert result.params == {
        "metric": "invoices_on_hold",
        "params": {"supplier_code": "vendorID_0042"},
    }


def test_on_hold_question_without_a_supplier_uses_the_metric_with_no_params() -> None:
    assert route("total value of invoices on hold for supplier X").kind == "clarify"
    result = route("total value of invoices on hold")
    assert result.kind == "sql"
    assert result.params == {"metric": "invoices_on_hold", "params": {}}


def test_open_purchase_order_value_is_sql() -> None:
    result = route("What is the total open purchase order value in EUR for vendorID_0007?")
    assert result.kind == "sql"
    assert result.params["metric"] == "open_po_value"
    assert result.params["params"] == {"supplier_code": "vendorID_0007"}


def test_invoice_status_and_document_source_breakdowns_are_sql() -> None:
    assert route("How many invoices by status are there?").params["metric"] == "invoices_by_status"
    assert route("How many documents by source system?").params["metric"] == "documents_by_source"


def test_a_supplier_id_in_an_aggregate_question_still_routes_to_sql() -> None:
    result = route("How many invoices are on hold for sup.bpi.vendorID_0042?")
    assert result.kind == "sql"
    assert result.params["params"] == {
        "supplier_code": "sup.bpi.vendorID_0042",
        "population": "held",
    }
    assert result.measure == "count"


def test_a_lookup_of_a_supplier_id_is_lookup() -> None:
    result = route("Show sup.bpi.vendorID_0001")
    assert result.kind == "lookup"
    assert result.params == {
        "entities": {
            "supplier": ["sup.bpi.vendorID_0001"],
            "purchase_order": [],
            "invoice": [],
            "document": [],
        }
    }


def test_a_document_that_references_a_purchase_order_id_is_lookup() -> None:
    result = route("Which documents reference purchase order po.bpi.companyID_0000.2000000001?")
    assert result.kind == "lookup"
    assert result.params["entities"]["purchase_order"] == ["po.bpi.companyID_0000.2000000001"]


def test_a_ten_digit_purchase_order_number_is_an_entity() -> None:
    result = route("Which documents mention purchase order 2000000001?")
    assert result.params["entities"]["purchase_order"] == ["2000000001"]


def test_a_document_id_is_an_entity_and_makes_a_lookup() -> None:
    result = route("Summarise DOC-000123 for me")
    assert result.kind == "lookup"
    assert result.params["entities"]["document"] == ["DOC-000123"]


def test_relation_words_route_to_graph() -> None:
    result = route("Which documents are linked to supplier vendorID_0001?")
    assert result.kind == "graph"
    assert result.params["entities"]["supplier"] == ["vendorID_0001"]


def test_an_open_question_without_rules_is_hybrid() -> None:
    result = route("What does the termination clause say about liability?")
    assert result == Route(kind="hybrid", params={}, parts=[])


def test_two_explicit_structured_halves_joined_by_and_are_composite() -> None:
    result = route(
        "total value of invoices on hold for vendorID_0001 and open PO value for vendorID_0001"
    )
    assert result.kind == "composite"
    assert [part.kind for part in result.parts] == ["sql", "sql"]
    assert result.parts[0].params["metric"] == "invoices_on_hold"
    assert result.parts[1].params["metric"] == "open_po_value"


def test_and_inside_a_text_question_is_not_composite() -> None:
    result = route("terms and conditions of the contract")
    assert result.kind == "hybrid" and result.parts == []


def test_supplier_codes_are_normalised_and_trailing_dots_removed() -> None:
    result = route("total value of invoices on hold for VENDORID_0042")
    assert result.params["params"] == {"supplier_code": "vendorID_0042"}
    trailing = route("Show sup.bpi.vendorID_0042.")
    assert trailing.params["entities"]["supplier"] == ["sup.bpi.vendorID_0042"]


def test_whitespace_is_collapsed_and_empty_questions_are_refused() -> None:
    assert route("  what   is \n  this  ").kind == "hybrid"
    with pytest.raises(ValueError, match="empty"):
        route("   ")


def test_every_metric_the_router_names_is_in_the_catalog() -> None:
    questions = [
        "total value of invoices on hold for vendorID_0001",
        "open purchase order value for vendorID_0001",
        "invoices by status",
        "documents by source",
    ]
    for question in questions:
        name = route(question).params["metric"]
        assert name in CATALOG


# Metric catalog -------------------------------------------------------------------------------


def test_catalog_has_only_named_metrics_over_kl_views() -> None:
    assert set(CATALOG) == {
        "invoices_on_hold",
        "open_invoice_value",
        "open_po_value",
        "invoices_by_status",
        "documents_by_source",
        "invoice_summary",
        "open_po_summary",
    }
    for metric in CATALOG.values():
        assert metric.sql.lstrip().upper().startswith("SELECT")
        assert "kl.v_" in metric.sql
        assert metric.description


def test_catalog_file_is_the_shipped_one() -> None:
    assert CATALOG_PATH.name == "metrics.yaml"
    assert CATALOG_PATH.parent.name == "config"
    assert CATALOG_PATH.is_file()


def test_build_returns_the_fixed_template_and_bound_values() -> None:
    sql, values = build("invoices_on_hold", {"supplier_code": "vendorID_0042"}, CATALOG)
    assert sql == CATALOG["invoices_on_hold"].sql
    assert values == {"supplier_code": "vendorID_0042"}


def test_build_fills_absent_optional_parameters_with_none() -> None:
    _, values = build("invoices_on_hold", {}, CATALOG)
    assert values == {"supplier_code": None}


def test_build_with_no_parameters_declared_binds_nothing() -> None:
    _, values = build("invoices_by_status", {}, CATALOG)
    assert values == {}


@pytest.mark.parametrize(
    "value",
    ["x' OR 1=1 --", "vendorID_0042; DROP TABLE kl.chunk", "vendor 42", "", 42],
)
def test_build_refuses_values_that_are_not_supplier_codes(value: object) -> None:
    with pytest.raises(MetricError):
        build("invoices_on_hold", {"supplier_code": value}, CATALOG)


def test_build_refuses_unknown_metrics_and_unknown_parameters() -> None:
    with pytest.raises(MetricError, match="unknown metric"):
        build("delete_everything", {}, CATALOG)
    with pytest.raises(MetricError, match="unknown parameter"):
        build("invoices_on_hold", {"user": "ct-admin"}, CATALOG)


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "metrics.yaml"
    path.write_text(body, encoding="utf-8")
    return path


BASE = """
version: 1
metrics:
  sample:
    description: test
    params:
      supplier_code: {type: supplier_code, required: false}
    sql: >-
      SELECT m.supplier_id FROM kl.v_metric_invoices_on_hold AS m
      WHERE %(supplier_code)s::text IS NULL OR m.supplier_id = %(supplier_code)s
"""


def test_a_well_formed_catalog_loads(tmp_path: Path) -> None:
    catalog = load_catalog(_write(tmp_path, BASE))
    assert isinstance(catalog["sample"], Metric)


@pytest.mark.parametrize(
    "replacement",
    [
        ("SELECT m.supplier_id FROM kl.v_metric_invoices_on_hold AS m", "DELETE FROM kl.chunk"),
        ("FROM kl.v_metric_invoices_on_hold AS m", "FROM raw.location_acl AS m"),
        ("WHERE %(supplier_code)s::text IS NULL", "WHERE %(other)s::text IS NULL"),
        ("WHERE %(supplier_code)s::text IS NULL", "WHERE 1=1; %(supplier_code)s::text IS NULL"),
        ("WHERE %(supplier_code)s::text IS NULL", "WHERE 100% AND %(supplier_code)s::text IS NULL"),
    ],
)
def test_unsafe_or_mismatched_sql_is_refused_at_load(
    tmp_path: Path, replacement: tuple[str, str]
) -> None:
    old, new = replacement
    with pytest.raises(MetricError):
        load_catalog(_write(tmp_path, BASE.replace(old, new)))


def test_a_declared_parameter_must_be_used(tmp_path: Path) -> None:
    body = BASE.replace(
        "      supplier_code: {type: supplier_code, required: false}",
        "      supplier_code: {type: supplier_code, required: false}\n"
        "      extra: {type: supplier_code, required: false}",
    )
    with pytest.raises(MetricError, match="declared but not used"):
        load_catalog(_write(tmp_path, body))


def test_an_unknown_parameter_type_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MetricError, match="unknown type"):
        load_catalog(_write(tmp_path, BASE.replace("type: supplier_code", "type: free_text")))


def test_a_required_parameter_must_be_given(tmp_path: Path) -> None:
    catalog = load_catalog(_write(tmp_path, BASE.replace("required: false", "required: true")))
    with pytest.raises(MetricError, match="required"):
        build("sample", {}, catalog)
