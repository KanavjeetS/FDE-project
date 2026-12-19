"""Catalogue entry delete_draft_po (the undo of raise_po; no undo of its own)."""

from typing import Any

import pytest
from test_catalogue_fakes import ACTION, PERSON, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import delete_draft_po
from ct_actions.ports import ErpTransient

PO = "PUR-ORD-1"


def erp_with(docstatus: int = 0) -> FakeErp:
    return FakeErp(
        docs={
            ("Purchase Order", PO): doc(
                "Purchase Order", PO, docstatus=docstatus, grand_total="425"
            )
        },
    )


def action(target: str = PO, params: dict[str, Any] | None = None) -> Any:
    return ctx(ActionType.DELETE_DRAFT_PO, target, params=params)


def test_delete_spec_identity() -> None:
    assert delete_draft_po.SPEC.action_type is ActionType.DELETE_DRAFT_PO
    assert delete_draft_po.SPEC.writes_erpnext is True
    assert delete_draft_po.SPEC.requires_confirmation is False


def test_precheck_ok_for_a_draft() -> None:
    result = delete_draft_po.SPEC.precheck(erp_with(), action())
    assert result.ok is True
    assert result.reason_code == "OK"
    assert dict(result.before)["docstatus"] == 0


def test_precheck_refuses_a_submitted_po() -> None:
    result = delete_draft_po.SPEC.precheck(erp_with(docstatus=1), action())
    assert (result.ok, result.reason_code) == (False, "NOT_DRAFT")


def test_precheck_refuses_a_missing_po() -> None:
    result = delete_draft_po.SPEC.precheck(FakeErp(), action())
    assert (result.ok, result.reason_code) == (False, "NOT_FOUND")


def test_precheck_resolves_the_draft_from_the_source_action() -> None:
    erp = erp_with()
    erp.by_action[("Purchase Order", ACTION)] = doc("Purchase Order", PO)
    result = delete_draft_po.SPEC.precheck(
        erp, action(target="", params={"source_action_id": ACTION})
    )
    assert result.ok is True


def test_precheck_refuses_when_the_source_action_left_no_draft() -> None:
    result = delete_draft_po.SPEC.precheck(
        FakeErp(), action(target="", params={"source_action_id": ACTION})
    )
    assert (result.ok, result.reason_code) == (False, "NOT_FOUND")


def test_execute_deletes_the_draft_with_the_action_identity() -> None:
    erp = erp_with()
    delete_draft_po.SPEC.execute(erp, action())
    call = erp.calls[0]
    assert call["kind"] == "delete_doc"
    assert call["doctype"] == "Purchase Order"
    assert call["name"] == PO
    assert call["on_behalf_of"] == PERSON
    assert call["action_id"] == ACTION


def test_execute_resolves_the_draft_from_the_source_action() -> None:
    erp = erp_with()
    erp.by_action[("Purchase Order", ACTION)] = doc("Purchase Order", PO)
    delete_draft_po.SPEC.execute(erp, action(target="", params={"source_action_id": ACTION}))
    assert erp.calls[0]["name"] == PO


def test_lookup_done_when_the_draft_is_already_gone() -> None:
    assert delete_draft_po.SPEC.lookup_done(FakeErp(), action()) is True
    assert delete_draft_po.SPEC.lookup_done(erp_with(), action()) is False


def test_lookup_done_propagates_other_errors() -> None:
    class Broken(FakeErp):
        def get_doc(self, doctype: str, name: str) -> Any:
            raise ErpTransient("http_503", 503)

    with pytest.raises(ErpTransient):
        delete_draft_po.SPEC.lookup_done(Broken(), action())


def test_lookup_done_for_a_source_action_with_no_draft_is_done() -> None:
    assert (
        delete_draft_po.SPEC.lookup_done(
            FakeErp(), action(target="", params={"source_action_id": ACTION})
        )
        is True
    )


def test_there_is_no_undo() -> None:
    with pytest.raises(ValueError, match="no_undo"):
        delete_draft_po.SPEC.undo(action(), {"docstatus": 0})
