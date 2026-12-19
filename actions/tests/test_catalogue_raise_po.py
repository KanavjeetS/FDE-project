"""Catalogue entry raise_po (DESIGN section 7: supplier not blocked, items exist, draft PO)."""

from decimal import Decimal
from typing import Any

import pytest
from test_catalogue_fakes import ACTION, MODIFIED, PERSON, SCENARIO_TS, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import raise_po

SUPPLIER = "ACME Bolts"
PARAMS: dict[str, Any] = {
    "company": "Learner Ltd",
    "currency": "EUR",
    "items": [
        {"item_code": "BOLT-M8", "qty": 10, "rate": "2.50", "schedule_date": "2027-01-15"},
        {"item_code": "NUT-M8", "qty": 4, "rate": "100", "schedule_date": "2027-01-20"},
    ],
}


def erp_with_supplier(**overrides: object) -> FakeErp:
    data: dict[str, object] = {"on_hold": 0, "hold_type": None}
    data.update(overrides)
    return FakeErp(docs={("Supplier", SUPPLIER): doc("Supplier", SUPPLIER, **data)})


def action(params: dict[str, Any] | None = None) -> Any:
    return ctx(ActionType.RAISE_PO, SUPPLIER, params=PARAMS if params is None else params)


def test_raise_po_spec_identity() -> None:
    assert raise_po.SPEC.action_type is ActionType.RAISE_PO
    assert raise_po.SPEC.writes_erpnext is True
    assert raise_po.SPEC.requires_confirmation is False


def test_precheck_ok_totals_the_items() -> None:
    result = raise_po.SPEC.precheck(erp_with_supplier(), action())
    assert result.ok is True
    assert result.reason_code == "OK"
    assert result.total_eur == Decimal("425")
    assert result.modified == MODIFIED
    assert dict(result.before) == {"supplier": SUPPLIER, "on_hold": 0, "hold_type": None}


def test_precheck_refuses_a_missing_supplier() -> None:
    result = raise_po.SPEC.precheck(FakeErp(), action())
    assert (result.ok, result.reason_code) == (False, "SUPPLIER_NOT_FOUND")


@pytest.mark.parametrize(
    ("hold_type", "blocked"),
    [("All", True), ("Invoices", True), ("Payments", False), (None, False)],
)
def test_supplier_blocked_for_invoices_only_by_all_or_invoices(
    hold_type: str | None, blocked: bool
) -> None:
    result = raise_po.SPEC.precheck(erp_with_supplier(on_hold=1, hold_type=hold_type), action())
    if blocked:
        assert (result.ok, result.reason_code) == (False, "SUPPLIER_BLOCKED")
    else:
        assert result.ok is True


@pytest.mark.parametrize(
    ("items", "code"),
    [
        (None, "NO_ITEMS"),
        ([], "NO_ITEMS"),
        (
            [{"item_code": "BOLT", "qty": 0, "rate": "1", "schedule_date": "2027-01-15"}],
            "ITEMS_INVALID",
        ),
        ([{"qty": 1, "rate": "1", "schedule_date": "2027-01-15"}], "ITEMS_INVALID"),
        (
            [{"item_code": "BOLT", "qty": 1, "rate": "-1", "schedule_date": "2027-01-15"}],
            "ITEMS_INVALID",
        ),
        ([{"item_code": "BOLT", "qty": 1, "rate": "1"}], "ITEMS_INVALID"),
        ("BOLT", "ITEMS_INVALID"),
    ],
)
def test_items_must_be_present_and_valid(items: object, code: str) -> None:
    params = {**PARAMS, "items": items}
    result = raise_po.SPEC.precheck(erp_with_supplier(), action(params))
    assert (result.ok, result.reason_code) == (False, code)


@pytest.mark.parametrize("missing", ["company", "currency"])
def test_company_and_currency_are_required(missing: str) -> None:
    params = {key: value for key, value in PARAMS.items() if key != missing}
    result = raise_po.SPEC.precheck(erp_with_supplier(), action(params))
    assert (result.ok, result.reason_code) == (False, "PARAMS_MISSING")


def test_execute_creates_a_draft_po_with_the_action_fields() -> None:
    erp = erp_with_supplier()
    raise_po.SPEC.execute(erp, action())
    create = erp.calls[0]
    assert create["kind"] == "create_doc"
    assert create["doctype"] == "Purchase Order"
    assert create["on_behalf_of"] == PERSON
    assert create["action_id"] == ACTION
    values = create["values"]
    assert values["supplier"] == SUPPLIER
    assert values["company"] == "Learner Ltd"
    assert values["currency"] == "EUR"
    assert values["items"] == PARAMS["items"]
    assert values["ct_scenario_ts"] == SCENARIO_TS
    assert values["transaction_date"] == "2026-12-19"
    assert "docstatus" not in values
    assert "ct_action_id" not in values


def test_execute_without_a_scenario_date_keeps_the_transaction_date_out() -> None:
    erp = erp_with_supplier()
    raise_po.SPEC.execute(erp, ctx(ActionType.RAISE_PO, SUPPLIER, params=PARAMS, scenario_ts=None))
    assert "transaction_date" not in erp.calls[0]["values"]


def test_lookup_done_finds_the_po_by_action_id() -> None:
    erp = FakeErp()
    assert raise_po.SPEC.lookup_done(erp, action()) is False
    erp.by_action[("Purchase Order", ACTION)] = doc("Purchase Order", "PUR-ORD-1")
    assert raise_po.SPEC.lookup_done(erp, action()) is True


def test_undo_deletes_the_draft_found_by_the_source_action() -> None:
    action_type, params = raise_po.SPEC.undo(action(), {"supplier": SUPPLIER})
    assert action_type is ActionType.DELETE_DRAFT_PO
    assert params == {"source_action_id": ACTION}
