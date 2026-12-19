"""Catalogue entry supplier_query (DESIGN section 7: email once, then a ToDo)."""

from decimal import Decimal
from typing import Any

import pytest
from test_catalogue_fakes import ACTION, PERSON, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import supplier_query
from ct_actions.ports import ErpRefused, ErpTransient

SUPPLIER = "ACME Bolts"
PO = "PUR-ORD-1"
COMM = "COMM-0001"
MAKE = "frappe.core.doctype.communication.email.make"
STAMP = "frappe.client.set_value"
ASSIGN = "frappe.desk.form.assign_to.add"


def params(**overrides: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "draft_approved_by": "alex.approver",
        "supplier_email": "accounts@acme.example",
        "subject": "Delivery date for PO PUR-ORD-1",
        "body": "Please confirm the promised delivery date.",
        "reference_doctype": "Purchase Order",
        "reference_name": PO,
    }
    base.update(overrides)
    return base


def erp(comm_name: str | None = COMM) -> FakeErp:
    response: dict[str, Any] = {"message": {"name": comm_name} if comm_name else {}}
    return FakeErp(
        docs={
            ("Supplier", SUPPLIER): doc("Supplier", SUPPLIER),
            ("Purchase Order", PO): doc("Purchase Order", PO, grand_total="425.00"),
        },
        call_responses={MAKE: response},
    )


def action(**overrides: object) -> Any:
    return ctx(ActionType.SUPPLIER_QUERY, SUPPLIER, params=params(**overrides))


def test_supplier_query_spec_identity_and_confirmation() -> None:
    assert supplier_query.SPEC.action_type is ActionType.SUPPLIER_QUERY
    assert supplier_query.SPEC.writes_erpnext is True
    assert supplier_query.SPEC.requires_confirmation is True


def test_precheck_ok_captures_reference_and_total() -> None:
    result = supplier_query.SPEC.precheck(erp(), action())
    assert result.ok is True
    assert result.reason_code == "OK"
    assert result.total_eur == Decimal("425.00")
    assert dict(result.before) == {
        "supplier": SUPPLIER,
        "reference_doctype": "Purchase Order",
        "reference_name": PO,
        "draft_approved_by": "alex.approver",
    }


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"draft_approved_by": ""}, "NO_APPROVER"),
        ({"draft_approved_by": None}, "NO_APPROVER"),
        ({"supplier_email": ""}, "NO_EMAIL"),
        ({"supplier_email": "accounts@acme.example\nBcc: x@y.example"}, "BAD_EMAIL"),
        ({"supplier_email": "no-at-sign"}, "BAD_EMAIL"),
        ({"subject": ""}, "NO_CONTENT"),
        ({"body": "   "}, "NO_CONTENT"),
        ({"reference_doctype": "Supplier"}, "BAD_REFERENCE"),
        ({"reference_name": ""}, "BAD_REFERENCE"),
        ({"send_email": 2}, "PARAMS_INVALID"),
    ],
)
def test_precheck_refusals(overrides: dict[str, object], code: str) -> None:
    result = supplier_query.SPEC.precheck(erp(), action(**overrides))
    assert (result.ok, result.reason_code) == (False, code)


def test_precheck_refuses_a_missing_supplier_or_reference() -> None:
    no_supplier = FakeErp(docs={("Purchase Order", PO): doc("Purchase Order", PO, grand_total="1")})
    assert supplier_query.SPEC.precheck(no_supplier, action()).reason_code == "SUPPLIER_NOT_FOUND"
    no_reference = FakeErp(docs={("Supplier", SUPPLIER): doc("Supplier", SUPPLIER)})
    assert supplier_query.SPEC.precheck(no_reference, action()).reason_code == "REFERENCE_NOT_FOUND"


def test_execute_sends_the_email_then_assigns_and_never_stamps_separately() -> None:
    # The ct_action_id stamp happens in ct_hooks, in the same insert as the email (task 5.4c).
    fake = erp()
    summary = supplier_query.SPEC.execute(fake, action())
    assert [call["dotted"] for call in fake.calls] == [MAKE, ASSIGN]
    assert STAMP not in [call["dotted"] for call in fake.calls]
    make, assign = (call["args"] for call in fake.calls)

    assert make == {
        "doctype": "Purchase Order",
        "name": PO,
        "recipients": ["accounts@acme.example"],
        "subject": "Delivery date for PO PUR-ORD-1",
        "content": "Please confirm the promised delivery date.",
        "communication_medium": "Email",
        "sent_or_received": "Sent",
        "send_email": 1,
    }
    assert summary == {"communication": COMM, "assigned": True}
    assert assign == {
        "args": {
            # assign_to names an ERPNext user (the person's login), not the person code
            "assign_to": [f"{PERSON}@ct.localhost"],
            "doctype": "Purchase Order",
            "name": PO,
            "description": "Delivery date for PO PUR-ORD-1",
        }
    }
    assert all(call["on_behalf_of"] == PERSON for call in fake.calls)
    assert all(call["action_id"] == ACTION for call in fake.calls)


def test_send_email_can_be_turned_off_for_a_draft_only_query() -> None:
    fake = erp()
    supplier_query.SPEC.execute(fake, action(send_email=0))
    assert fake.calls[0]["args"]["send_email"] == 0


def test_a_send_that_returns_no_name_still_assigns_the_todo() -> None:
    fake = erp(comm_name=None)
    summary = supplier_query.SPEC.execute(fake, action())
    assert [call["dotted"] for call in fake.calls] == [MAKE, ASSIGN]
    assert summary == {"communication": None, "assigned": True}


def test_lookup_done_finds_the_communication_by_action_id() -> None:
    fake = erp()
    assert supplier_query.SPEC.lookup_done(fake, action()) is False
    fake.by_action[("Communication", ACTION)] = doc("Communication", COMM)
    assert supplier_query.SPEC.lookup_done(fake, action()) is True


def test_undo_closes_the_query_for_the_person_who_was_assigned() -> None:
    action_type, undo_params = supplier_query.SPEC.undo(
        action(),
        {"supplier": SUPPLIER, "reference_doctype": "Purchase Order", "reference_name": PO},
    )
    assert action_type is ActionType.CLOSE_QUERY
    assert undo_params == {
        "reference_doctype": "Purchase Order",
        "reference_name": PO,
        "assign_to": PERSON,
    }


# --- C1: the ToDo is a best-effort secondary; the email is never sent twice ---------------------


def test_a_failed_todo_is_recorded_as_secondary_and_the_email_is_sent_once() -> None:
    fake = erp()
    fake.failures[ASSIGN] = ErpTransient("ERP_UNAVAILABLE", 503)
    summary = supplier_query.SPEC.execute(fake, action())
    assert summary == {"communication": COMM, "assigned": False, "secondary_failed": "ToDo"}
    assert [call["dotted"] for call in fake.calls] == [MAKE, ASSIGN]
    assert [call["dotted"] for call in fake.calls].count(MAKE) == 1


def test_a_refused_todo_is_best_effort_too() -> None:
    fake = erp()
    fake.failures[ASSIGN] = ErpRefused("ERP_REFUSED", 422)
    summary = supplier_query.SPEC.execute(fake, action())
    assert summary["secondary_failed"] == "ToDo"
    assert summary["communication"] == COMM


def test_lookup_done_assigns_only_the_missing_todo_when_the_email_exists() -> None:
    fake = erp()
    fake.by_action[("Communication", ACTION)] = doc("Communication", COMM)
    assert supplier_query.SPEC.lookup_done(fake, action()) is True
    assert [call["dotted"] for call in fake.calls] == [ASSIGN]
    assert MAKE not in [call["dotted"] for call in fake.calls]


def test_lookup_done_does_not_assign_again_when_the_todo_is_open() -> None:
    fake = erp()
    fake.by_action[("Communication", ACTION)] = doc("Communication", COMM)
    fake.todos.add(("Purchase Order", PO, f"{PERSON}@ct.localhost"))
    assert supplier_query.SPEC.lookup_done(fake, action()) is True
    assert fake.calls == []


def test_lookup_done_is_still_true_when_the_repair_of_the_todo_fails() -> None:
    fake = erp()
    fake.by_action[("Communication", ACTION)] = doc("Communication", COMM)
    fake.failures[ASSIGN] = ErpTransient("ERP_UNAVAILABLE", 503)
    assert supplier_query.SPEC.lookup_done(fake, action()) is True
    assert supplier_query.SPEC.secondary_gap(fake, action()) == "ToDo"


def test_secondary_gap_is_none_once_the_todo_is_open() -> None:
    fake = erp()
    assert supplier_query.SPEC.secondary_gap(fake, action()) == "ToDo"
    fake.todos.add(("Purchase Order", PO, f"{PERSON}@ct.localhost"))
    assert supplier_query.SPEC.secondary_gap(fake, action()) is None
