"""Catalogue entry approve_po (DESIGN section 7: workflow Approve, or submit when no workflow)."""

import json
from decimal import Decimal
from typing import Any

import pytest
from test_catalogue_fakes import ACTION, MODIFIED, PERSON, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import approve_po

PO = "PUR-ORD-1"


def po(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "docstatus": 0,
        "owner": "ana.clerk",
        "grand_total": "5000.00",
        "per_received": 0,
        "per_billed": 0,
    }
    base.update(overrides)
    return base


def erp_with(**overrides: object) -> FakeErp:
    return FakeErp(docs={("Purchase Order", PO): doc("Purchase Order", PO, **po(**overrides))})


def action() -> Any:
    return ctx(ActionType.APPROVE_PO, PO)


# --- precheck ---------------------------------------------------------------------------------


def test_approve_spec_identity() -> None:
    assert approve_po.SPEC.action_type is ActionType.APPROVE_PO
    assert approve_po.SPEC.writes_erpnext is True
    assert approve_po.SPEC.requires_confirmation is False


def test_precheck_ok_for_a_draft_without_workflow_and_captures_undo_fields() -> None:
    result = approve_po.SPEC.precheck(erp_with(), action())
    assert result.ok is True
    assert result.reason_code == "OK"
    assert result.total_eur == Decimal("5000.00")
    assert result.modified == MODIFIED
    assert dict(result.before) == {
        "docstatus": 0,
        "owner": "ana.clerk",
        "workflow_state": None,
        "per_received": 0,
        "per_billed": 0,
        "modified": MODIFIED,
        "requester": None,  # the PO names no raiser here
    }


def test_precheck_ok_for_a_pending_workflow_state() -> None:
    erp = erp_with(workflow_state="Pending Approval")
    result = approve_po.SPEC.precheck(erp, action())
    assert result.ok is True


def test_precheck_refuses_an_already_approved_po() -> None:
    assert (
        approve_po.SPEC.precheck(erp_with(docstatus=1), action()).reason_code == "ALREADY_APPROVED"
    )
    approved = approve_po.SPEC.precheck(erp_with(workflow_state="Approved"), action())
    assert (approved.ok, approved.reason_code) == (False, "ALREADY_APPROVED")


@pytest.mark.parametrize(
    "overrides",
    [{"docstatus": 2}, {"workflow_state": "Rejected"}],
)
def test_precheck_refuses_a_po_that_is_not_pending(overrides: dict[str, object]) -> None:
    result = approve_po.SPEC.precheck(erp_with(**overrides), action())
    assert (result.ok, result.reason_code) == (False, "NOT_PENDING")


# --- execute ----------------------------------------------------------------------------------


def test_execute_uses_the_workflow_when_the_site_has_one() -> None:
    erp = erp_with(workflow_state="Pending Approval")
    summary = approve_po.SPEC.execute(erp, action())
    call = erp.calls[0]
    assert call["kind"] == "call_method"
    assert call["dotted"] == "frappe.model.workflow.apply_workflow"
    assert call["args"]["action"] == "Approve"
    sent_doc = json.loads(call["args"]["doc"])
    assert sent_doc["name"] == PO
    assert sent_doc["workflow_state"] == "Pending Approval"
    assert call["on_behalf_of"] == PERSON
    assert call["action_id"] == ACTION
    assert summary["path"] == "workflow"


def test_execute_submits_when_there_is_no_workflow() -> None:
    erp = erp_with()
    summary = approve_po.SPEC.execute(erp, action())
    call = erp.calls[0]
    assert call["kind"] == "run_doc_method"
    assert call["doctype"] == "Purchase Order"
    assert call["name"] == PO
    assert call["method"] == "submit"
    assert call["args"] == {}
    assert summary["path"] == "submit"


# --- resume (a held PO goes back to Submitted) ------------------------------------------------


def resume_action() -> Any:
    return ctx(ActionType.APPROVE_PO, PO, params={"resume": True})


def test_precheck_resume_ok_for_a_submitted_po_that_is_on_hold() -> None:
    erp = erp_with(docstatus=1, status="On Hold")
    result = approve_po.SPEC.precheck(erp, resume_action())
    assert (result.ok, result.reason_code) == (True, "OK")
    assert dict(result.before)["docstatus"] == 1


def test_precheck_resume_refuses_a_po_that_is_not_on_hold() -> None:
    erp = erp_with(docstatus=1, status="To Receive and Bill")
    result = approve_po.SPEC.precheck(erp, resume_action())
    assert (result.ok, result.reason_code) == (False, "NOT_ON_HOLD")


def test_execute_resume_sets_the_po_back_to_submitted_with_update_status() -> None:
    erp = erp_with(docstatus=1, status="On Hold")
    summary = approve_po.SPEC.execute(erp, resume_action())
    assert len(erp.calls) == 1
    call = erp.calls[0]
    assert call["kind"] == "call_method"
    assert call["dotted"] == "erpnext.buying.doctype.purchase_order.purchase_order.update_status"
    assert call["args"] == {"status": "Submitted", "name": PO}
    assert call["on_behalf_of"] == PERSON
    assert call["action_id"] == ACTION
    assert summary == {"path": "resume", "method": "update_status"}


@pytest.mark.parametrize(
    ("overrides", "done"),
    [({"status": "On Hold"}, False), ({"status": "To Receive and Bill"}, True)],
)
def test_lookup_done_for_resume_is_the_po_no_longer_on_hold(
    overrides: dict[str, object], done: bool
) -> None:
    erp = erp_with(docstatus=1, **overrides)
    assert approve_po.SPEC.lookup_done(erp, resume_action()) is done


def test_undo_of_a_resume_puts_the_po_back_on_hold_and_never_cancels() -> None:
    # Even with nothing received or billed, undoing a resume must not cancel the PO.
    action_type, params = approve_po.SPEC.undo(
        resume_action(), {"docstatus": 1, "per_received": 0, "per_billed": 0}
    )
    assert action_type is ActionType.HOLD_PO
    assert params == {"po": PO, "mode": "hold"}


# --- lookup and undo --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "done"),
    [
        ({"docstatus": 1}, True),
        ({"workflow_state": "Approved"}, True),
        ({"docstatus": 0}, False),
    ],
)
def test_lookup_done_when_the_po_is_approved(overrides: dict[str, object], done: bool) -> None:
    assert approve_po.SPEC.lookup_done(erp_with(**overrides), action()) is done


@pytest.mark.parametrize(
    ("received", "billed", "mode"),
    [(0, 0, "cancel"), (50, 0, "hold"), (0, 10, "hold"), ("0.0", "0", "cancel")],
)
def test_undo_cancels_only_when_nothing_is_received_or_billed(
    received: Any, billed: Any, mode: str
) -> None:
    action_type, params = approve_po.SPEC.undo(
        action(), {"docstatus": 1, "per_received": received, "per_billed": billed}
    )
    assert action_type is ActionType.HOLD_PO
    assert params == {"po": PO, "mode": mode}


# --- C4: the requester of the PO is read from its ct_on_behalf_of field ---------------------------


def test_precheck_records_the_requester_code_from_the_po_erp_user() -> None:
    fake = erp_with(ct_on_behalf_of="ben.buyer@ct.localhost")
    result = approve_po.SPEC.precheck(fake, ctx(ActionType.APPROVE_PO, PO))
    assert result.before["requester"] == "ben.buyer"


def test_precheck_records_no_requester_when_the_po_names_none() -> None:
    fake = erp_with()
    result = approve_po.SPEC.precheck(fake, ctx(ActionType.APPROVE_PO, PO))
    assert result.before.get("requester") is None
