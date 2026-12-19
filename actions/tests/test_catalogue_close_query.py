"""Catalogue entry close_query (undo of supplier_query; closes the assignment)."""

from typing import Any

import pytest
from test_catalogue_fakes import ACTION, PERSON, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import close_query

PO = "PUR-ORD-1"
REMOVE = "frappe.desk.form.assign_to.remove"
GET_VALUE = "frappe.client.get_value"
PERSON_ASSIGNEE = "alex.approver"


def params(**overrides: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "reference_doctype": "Purchase Order",
        "reference_name": PO,
        "assign_to": PERSON_ASSIGNEE,
    }
    base.update(overrides)
    return base


def erp(open_todo: dict[str, Any] | None = None) -> FakeErp:
    return FakeErp(
        docs={("Purchase Order", PO): doc("Purchase Order", PO, grand_total="425.00")},
        call_responses={GET_VALUE: {"message": open_todo}},
    )


def action(**overrides: object) -> Any:
    return ctx(ActionType.CLOSE_QUERY, "ACME Bolts", params=params(**overrides))


def test_close_query_spec_identity() -> None:
    assert close_query.SPEC.action_type is ActionType.CLOSE_QUERY
    assert close_query.SPEC.writes_erpnext is True
    assert close_query.SPEC.requires_confirmation is False


def test_precheck_ok_for_a_present_reference() -> None:
    result = close_query.SPEC.precheck(erp(), action())
    assert result.ok is True
    assert result.reason_code == "OK"
    assert dict(result.before)["reference_name"] == PO


@pytest.mark.parametrize(
    "overrides",
    [
        {"assign_to": ""},
        {"assign_to": None},
        {"reference_doctype": "Supplier"},
        {"reference_name": ""},
    ],
)
def test_precheck_refuses_incomplete_or_foreign_params(overrides: dict[str, object]) -> None:
    result = close_query.SPEC.precheck(erp(), action(**overrides))
    assert result.ok is False
    assert result.reason_code in {"PARAMS_MISSING", "BAD_REFERENCE"}


def test_precheck_refuses_a_missing_reference() -> None:
    result = close_query.SPEC.precheck(FakeErp(), action())
    assert (result.ok, result.reason_code) == (False, "REFERENCE_NOT_FOUND")


def test_execute_removes_the_assignment_on_the_reference() -> None:
    fake = erp()
    close_query.SPEC.execute(fake, action())
    call = fake.calls[0]
    assert call["kind"] == "call_method"
    assert call["dotted"] == REMOVE
    # assign_to names the ERPNext user of the assignee, the login the ToDo was assigned to
    assert call["args"] == {
        "doctype": "Purchase Order",
        "name": PO,
        "assign_to": f"{PERSON_ASSIGNEE}@ct.localhost",
    }
    assert call["on_behalf_of"] == PERSON
    assert call["action_id"] == ACTION


def test_lookup_done_when_no_open_todo_is_left_for_the_person() -> None:
    assert close_query.SPEC.lookup_done(erp(open_todo=None), action()) is True
    assert close_query.SPEC.lookup_done(erp(open_todo={"name": "TODO-0001"}), action()) is False


def test_lookup_asks_for_open_todos_on_the_reference_only() -> None:
    fake = erp(open_todo=None)
    close_query.SPEC.lookup_done(fake, action())
    call = fake.calls[0]
    assert call["dotted"] == GET_VALUE
    assert call["args"] == {
        "doctype": "ToDo",
        "fieldname": "name",
        "filters": {
            "reference_type": "Purchase Order",
            "reference_name": PO,
            "allocated_to": PERSON_ASSIGNEE,
            "status": "Open",
        },
    }


def test_there_is_no_undo() -> None:
    with pytest.raises(ValueError, match="no_undo"):
        close_query.SPEC.undo(action(), {})
