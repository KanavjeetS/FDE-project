"""Catalogue entry hold_po (DESIGN section 7: cancel, or On Hold via update_status)."""

from typing import Any

import pytest
from test_catalogue_fakes import ACTION, PERSON, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import hold_po

PO = "PUR-ORD-1"


def erp_with(**overrides: object) -> FakeErp:
    data: dict[str, object] = {
        "docstatus": 1,
        "status": "To Receive and Bill",
        "grand_total": "900",
    }
    data.update(overrides)
    return FakeErp(docs={("Purchase Order", PO): doc("Purchase Order", PO, **data)})


def action(mode: Any) -> Any:
    params = {} if mode is None else {"mode": mode}
    return ctx(ActionType.HOLD_PO, PO, params=params)


def test_hold_po_spec_identity() -> None:
    assert hold_po.SPEC.action_type is ActionType.HOLD_PO
    assert hold_po.SPEC.writes_erpnext is True
    assert hold_po.SPEC.requires_confirmation is False


@pytest.mark.parametrize("mode", [None, "", "delete", "CANCEL"])
def test_precheck_refuses_an_unknown_mode(mode: str | None) -> None:
    result = hold_po.SPEC.precheck(erp_with(), action(mode))
    assert (result.ok, result.reason_code) == (False, "MODE_INVALID")


@pytest.mark.parametrize("mode", ["cancel", "hold"])
def test_precheck_ok_for_a_submitted_po(mode: str) -> None:
    result = hold_po.SPEC.precheck(erp_with(), action(mode))
    assert result.ok is True
    assert result.reason_code == "OK"
    assert result.total_eur is not None
    assert dict(result.before)["status"] == "To Receive and Bill"


def test_precheck_refuses_a_draft_po() -> None:
    result = hold_po.SPEC.precheck(erp_with(docstatus=0), action("hold"))
    assert (result.ok, result.reason_code) == (False, "NOT_SUBMITTED")


def test_precheck_refuses_a_cancelled_po() -> None:
    result = hold_po.SPEC.precheck(erp_with(docstatus=2), action("cancel"))
    assert (result.ok, result.reason_code) == (False, "ALREADY_CANCELLED")


def test_precheck_refuses_a_po_already_on_hold_for_hold_mode() -> None:
    result = hold_po.SPEC.precheck(erp_with(status="On Hold"), action("hold"))
    assert (result.ok, result.reason_code) == (False, "ALREADY_ON_HOLD")


def test_execute_cancel_runs_cancel_on_the_po() -> None:
    erp = erp_with()
    hold_po.SPEC.execute(erp, action("cancel"))
    call = erp.calls[0]
    assert call["kind"] == "run_doc_method"
    assert call["doctype"] == "Purchase Order"
    assert call["name"] == PO
    assert call["method"] == "cancel"
    assert call["on_behalf_of"] == PERSON
    assert call["action_id"] == ACTION


def test_execute_hold_calls_update_status_with_on_hold() -> None:
    erp = erp_with()
    hold_po.SPEC.execute(erp, action("hold"))
    call = erp.calls[0]
    assert call["kind"] == "call_method"
    assert call["dotted"] == "erpnext.buying.doctype.purchase_order.purchase_order.update_status"
    assert call["args"] == {"status": "On Hold", "name": PO}


def test_execute_rejects_an_unknown_mode_without_writing() -> None:
    erp = erp_with()
    with pytest.raises(ValueError, match="mode"):
        hold_po.SPEC.execute(erp, action("delete"))
    assert erp.calls == []


@pytest.mark.parametrize(
    ("overrides", "done"),
    [({"docstatus": 2}, True), ({"status": "On Hold"}, True), ({"docstatus": 1}, False)],
)
def test_lookup_done_when_cancelled_or_on_hold(overrides: dict[str, object], done: bool) -> None:
    assert hold_po.SPEC.lookup_done(erp_with(**overrides), action("hold")) is done


def test_undo_of_hold_is_resume_of_the_held_po() -> None:
    action_type, params = hold_po.SPEC.undo(
        action("hold"), {"docstatus": 1, "status": "To Receive and Bill"}
    )
    assert action_type is ActionType.APPROVE_PO
    assert params == {"po": PO, "resume": True}


def test_undo_of_cancel_does_not_exist() -> None:
    with pytest.raises(ValueError, match="no_undo"):
        hold_po.SPEC.undo(action("cancel"), {"docstatus": 1})
