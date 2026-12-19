"""Host tests for the ERPNext write guard (task 5.3, DESIGN section 7 step 4, ct_hooks/guard.py).

decide() and operation_of() are pure: they run with plain pytest. The frappe adapter
(before_request, before_insert) is tested against fake frappe modules, as test_rotate.py does.
The live check is G5.4 on learner1.localhost, not here.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks import guard  # noqa: E402
from ct_hooks.guard import (  # noqa: E402
    DEFAULT_SERVICE_USER,
    REFUSAL_MESSAGE,
    Decision,
    decide,
    operation_of,
)

SERVICE = "ct-service@ct.localhost"
CUSTOM_FIELDS_PATH = CT_HOOKS_ROOT / "ct_hooks" / "projection" / "custom_fields.py"

# What ERPNext would answer for each person: a role set for an enabled user, None otherwise.
PEOPLE: Final[dict[str, frozenset[str] | None]] = {
    "clerk@bpi.example": frozenset({"Accounts User"}),
    "ap.manager@bpi.example": frozenset({"Accounts Manager"}),
    "buyer@bpi.example": frozenset({"Purchase User"}),
    "pm@bpi.example": frozenset({"Purchase Manager"}),
    "nobody@bpi.example": frozenset({"Sales User"}),
    "disabled@bpi.example": None,
}

GUARDED_OPS: Final[list[str]] = sorted(guard.ROLES_BY_OP)

ALLOWED_CASES: Final[list[tuple[str, str]]] = [
    ("invoice.block", "clerk@bpi.example"),
    ("invoice.block", "ap.manager@bpi.example"),
    ("invoice.unblock", "clerk@bpi.example"),
    ("invoice.unblock", "ap.manager@bpi.example"),
    ("po.create", "buyer@bpi.example"),
    ("po.create", "pm@bpi.example"),
    ("po.approve", "pm@bpi.example"),
    ("po.update_status", "pm@bpi.example"),
    ("communication.send", "buyer@bpi.example"),
    ("communication.send", "clerk@bpi.example"),
    ("communication.insert", "buyer@bpi.example"),
    ("communication.insert", "clerk@bpi.example"),
    ("assign_to.add", "buyer@bpi.example"),
    ("assign_to.add", "clerk@bpi.example"),
    ("po.delete", "buyer@bpi.example"),
    ("po.delete", "pm@bpi.example"),
    ("po.cancel", "pm@bpi.example"),
    ("todo.close", "buyer@bpi.example"),
    ("todo.close", "clerk@bpi.example"),
]

WRONG_ROLE_CASES: Final[list[tuple[str, str]]] = [
    ("invoice.block", "buyer@bpi.example"),
    ("invoice.block", "pm@bpi.example"),
    ("invoice.unblock", "buyer@bpi.example"),
    ("invoice.unblock", "pm@bpi.example"),
    ("po.create", "clerk@bpi.example"),
    ("po.create", "ap.manager@bpi.example"),
    ("po.approve", "buyer@bpi.example"),
    ("po.approve", "clerk@bpi.example"),
    ("po.approve", "ap.manager@bpi.example"),
    ("po.update_status", "buyer@bpi.example"),
    ("communication.send", "pm@bpi.example"),
    ("communication.insert", "pm@bpi.example"),
    ("assign_to.add", "pm@bpi.example"),
    ("po.delete", "clerk@bpi.example"),
    ("po.delete", "ap.manager@bpi.example"),
    ("po.cancel", "buyer@bpi.example"),
    ("po.cancel", "clerk@bpi.example"),
    ("po.cancel", "ap.manager@bpi.example"),
    ("todo.close", "pm@bpi.example"),
    ("todo.close", "ap.manager@bpi.example"),
]


class Spy:
    """A roles_of stand-in that records every lookup."""

    def __init__(self, people: dict[str, frozenset[str] | None] = PEOPLE) -> None:
        self.people = people
        self.asked: list[str] = []

    def __call__(self, user: str) -> frozenset[str] | None:
        self.asked.append(user)
        return self.people.get(user)


# -- the role table (DESIGN section 7 and PHASE_5_PLAN A5) ---------------------


def test_the_role_table_matches_the_design_matrix() -> None:
    assert {
        "invoice.block": {"Accounts User", "Accounts Manager"},
        "invoice.unblock": {"Accounts User", "Accounts Manager"},
        "po.create": {"Purchase User", "Purchase Manager"},
        "po.approve": {"Purchase Manager"},
        "po.update_status": {"Purchase Manager"},
        "communication.send": {"Purchase User", "Accounts User"},
        "communication.insert": {"Purchase User", "Accounts User"},
        "assign_to.add": {"Purchase User", "Accounts User"},
        "po.delete": {"Purchase User", "Purchase Manager"},
        "po.cancel": {"Purchase Manager"},
        "todo.close": {"Purchase User", "Accounts User"},
    } == guard.ROLES_BY_OP


# -- pure decisions ----------------------------------------------------------


@pytest.mark.parametrize(("op", "user"), ALLOWED_CASES)
def test_a_person_with_an_allowed_role_passes(op: str, user: str) -> None:
    spy = Spy()
    assert decide(op, SERVICE, SERVICE, user, spy) == Decision(True, "allowed")
    assert spy.asked == [user]


@pytest.mark.parametrize(("op", "user"), WRONG_ROLE_CASES)
def test_a_person_with_the_wrong_role_is_refused(op: str, user: str) -> None:
    assert decide(op, SERVICE, SERVICE, user, Spy()) == Decision(False, "role_missing")


@pytest.mark.parametrize("op", GUARDED_OPS)
def test_a_person_with_no_role_is_refused_for_every_guarded_op(op: str) -> None:
    assert decide(op, SERVICE, SERVICE, "nobody@bpi.example", Spy()) == Decision(
        False, "role_missing"
    )


@pytest.mark.parametrize("op", GUARDED_OPS)
@pytest.mark.parametrize("user", ["disabled@bpi.example", "ghost@bpi.example"])
def test_a_disabled_or_missing_user_is_refused(op: str, user: str) -> None:
    # roles_of returns None for a disabled or unknown user, whatever roles the row once had.
    assert decide(op, SERVICE, SERVICE, user, Spy()) == Decision(False, "on_behalf_of_not_enabled")


@pytest.mark.parametrize("op", GUARDED_OPS)
@pytest.mark.parametrize("person", [None, "", "   "])
def test_a_guarded_write_without_on_behalf_of_is_refused(op: str, person: str | None) -> None:
    spy = Spy()
    assert decide(op, SERVICE, SERVICE, person, spy) == Decision(False, "on_behalf_of_missing")
    assert spy.asked == []


@pytest.mark.parametrize("op", GUARDED_OPS)
@pytest.mark.parametrize("session", ["Administrator", "buyer@bpi.example", "Guest"])
def test_other_callers_pass_untouched(op: str, session: str) -> None:
    spy = Spy()
    assert decide(op, session, SERVICE, None, spy) == Decision(True, "not_service_user")
    assert spy.asked == []


def test_only_the_configured_service_user_name_is_guarded() -> None:
    spy = Spy()
    decided = decide("po.create", "ct-service@ct.localhost", "svc@site.example", None, spy)
    assert decided == Decision(True, "not_service_user")
    assert decide("po.create", "svc@site.example", "svc@site.example", None, Spy()) == Decision(
        False, "on_behalf_of_missing"
    )


@pytest.mark.parametrize("op", ["erp.delete_everything", "invoice.submit", "", None])
def test_an_unknown_op_is_not_guarded(op: str | None) -> None:
    spy = Spy()
    assert decide(op, SERVICE, SERVICE, None, spy) == Decision(True, "not_guarded")
    assert spy.asked == []


def test_the_decision_carries_no_caller_input() -> None:
    # The refusal reason is a code. It never echoes the person named or any form value.
    assert set(Decision.__dataclass_fields__) == {"allowed", "reason_code"}


# -- mapping a request to its operation (pure) --------------------------------


@pytest.mark.parametrize(
    ("http_method", "path", "form", "expected"),
    [
        ("POST", "/api/resource/Purchase Order", {}, "po.create"),
        ("POST", "/api/resource/Purchase%20Order", {}, "po.create"),
        ("POST", "/api/resource/Purchase Order/", {}, "po.create"),
        ("GET", "/api/resource/Purchase Order", {}, None),
        ("PUT", "/api/resource/Purchase Order/PO-0001", {}, None),
        (
            "POST",
            "/api/resource/Purchase Invoice/ACC-PINV-1",
            {"run_method": "block_invoice"},
            "invoice.block",
        ),
        (
            "PUT",
            "/api/resource/Purchase Invoice/ACC-PINV-1",
            {"run_method": "unblock_invoice"},
            "invoice.unblock",
        ),
        ("POST", "/api/resource/Purchase Invoice/ACC-PINV-1", {"run_method": "submit"}, None),
        ("POST", "/api/resource/Purchase Invoice/ACC-PINV-1", {}, None),
        ("POST", "/api/resource/Supplier/SUP-1", {"run_method": "block_invoice"}, None),
        (
            "POST",
            "/api/method/frappe.model.workflow.apply_workflow",
            {"doc": json.dumps({"doctype": "Purchase Order", "name": "PO-1"}), "action": "Approve"},
            "po.approve",
        ),
        (
            "POST",
            "/api/method/frappe.model.workflow.apply_workflow",
            {"doc": {"doctype": "Purchase Order"}, "action": "Approve"},
            "po.approve",
        ),
        (
            "POST",
            "/api/method/frappe.model.workflow.apply_workflow",
            {"doc": json.dumps({"doctype": "Purchase Invoice", "name": "ACC-PINV-1"})},
            None,
        ),
        # An unreadable doc fails closed: it is treated as a Purchase Order approval.
        ("POST", "/api/method/frappe.model.workflow.apply_workflow", {"doc": "{bad"}, "po.approve"),
        (
            "POST",
            "/api/method/erpnext.buying.doctype.purchase_order.purchase_order.update_status",
            {"name": "PO-1", "status": "On Hold"},
            "po.update_status",
        ),
        (
            "POST",
            "/api/method/frappe.core.doctype.communication.email.make",
            {},
            "communication.send",
        ),
        ("POST", "/api/method/frappe.desk.form.assign_to.add", {}, "assign_to.add"),
        (
            "POST",
            "/api/method/run_doc_method",
            {"method": "block_invoice", "dt": "Purchase Invoice", "dn": "ACC-PINV-1"},
            "invoice.block",
        ),
        (
            "POST",
            "/api/method/run_doc_method",
            {"method": "approve", "dt": "Purchase Order"},
            None,
        ),
        ("DELETE", "/api/resource/Purchase Order/PO-0001", {}, "po.delete"),
        ("DELETE", "/api/resource/Purchase%20Order/PO-0001", {}, "po.delete"),
        ("DELETE", "/api/resource/Purchase Invoice/ACC-PINV-1", {}, None),
        ("DELETE", "/api/resource/Communication/COMM-1", {}, None),
        ("POST", "/api/resource/Purchase Order/PO-0001", {"run_method": "cancel"}, "po.cancel"),
        ("PUT", "/api/resource/Purchase Order/PO-0001", {"run_method": "cancel"}, "po.cancel"),
        ("POST", "/api/resource/Purchase Order/PO-0001", {"run_method": "submit"}, None),
        (
            "POST",
            "/api/method/run_doc_method",
            {"method": "cancel", "dt": "Purchase Order", "dn": "PO-0001"},
            "po.cancel",
        ),
        (
            "POST",
            "/api/method/run_doc_method",
            {"method": "submit", "dt": "Purchase Order", "dn": "PO-0001"},
            None,
        ),
        ("POST", "/api/method/frappe.desk.form.assign_to.remove", {}, "todo.close"),
        ("PUT", "/api/resource/ToDo/TODO-0001", {"status": "Closed"}, "todo.close"),
        ("PUT", "/api/resource/ToDo/TODO-0001", {}, "todo.close"),
        (
            "POST",
            "/api/method/run_doc_method",
            {"method": "close", "dt": "ToDo", "dn": "TODO-0001"},
            "todo.close",
        ),
        ("GET", "/api/resource/ToDo/TODO-0001", {}, None),
        ("POST", "/api/resource/ToDo", {}, None),
        ("DELETE", "/api/resource/ToDo/TODO-0001", {}, None),
        ("POST", "/api/method/frappe.client.get_list", {"doctype": "Purchase Order"}, None),
        (
            "POST",
            "/api/method/frappe.client.cancel",
            {"doctype": "Purchase Order", "name": "PO-1"},
            "po.cancel",
        ),
        (
            "POST",
            "/api/method/frappe.client.delete",
            {"doctype": "Purchase Order", "name": "PO-1"},
            "po.delete",
        ),
        (
            "POST",
            "/api/method/frappe.client.submit",
            {"doc": json.dumps({"doctype": "Purchase Order", "name": "PO-1"})},
            "po.approve",
        ),
        (
            "POST",
            "/api/method/frappe.client.submit",
            {"doc": {"doctype": "Purchase Order"}},
            "po.approve",
        ),
        ("POST", "/api/method/frappe.client.cancel", {"doctype": "Purchase Invoice"}, None),
        ("POST", "/api/method/frappe.client.delete", {"doctype": "Communication"}, None),
        (
            "POST",
            "/api/method/frappe.client.submit",
            {"doc": {"doctype": "Purchase Invoice"}},
            None,
        ),
        ("POST", "/api/method/frappe.client.cancel", {}, None),
        ("POST", "/api/method/ct_hooks.api.find_communication", {"action_id": "act.ct.1"}, None),
    ],
)
def test_operation_of_maps_each_write_to_its_operation(
    http_method: str, path: str, form: dict[str, Any], expected: str | None
) -> None:
    assert operation_of(http_method, path, form) == expected


# -- hooks.py keeps its keys and names the guard -------------------------------


def test_hooks_keep_the_existing_keys_and_name_the_guard() -> None:
    from ct_hooks import hooks

    assert hooks.app_name == "ct_hooks"
    assert hooks.app_title == "CT Hooks"
    assert hooks.app_publisher == "P2P Control Tower contributors"
    assert hooks.app_email == "noreply@example.invalid"
    assert hooks.app_license == "AGPL-3.0"
    assert hooks.required_apps == ["erpnext"]
    # frappe runs before_request before validate_auth, so a token request is still a Guest there.
    # The guard is an auth hook: frappe calls it after the API key or token is validated.
    assert hooks.auth_hooks == ["ct_hooks.guard.before_request"]
    assert not getattr(hooks, "before_request", [])
    assert hooks.doc_events == {
        "Purchase Order": {"before_insert": "ct_hooks.guard.before_insert"},
        "Communication": {"before_insert": "ct_hooks.guard.before_insert"},
    }


def test_every_hook_path_resolves_to_a_callable() -> None:
    from ct_hooks import hooks

    paths = list(hooks.auth_hooks)
    for handlers in hooks.doc_events.values():
        paths.extend(handlers.values())
    for dotted in paths:
        module_name, _, attr = dotted.rpartition(".")
        assert callable(getattr(importlib.import_module(module_name), attr)), dotted


# -- the frappe adapter, against fake frappe modules ---------------------------


class FakePermissionError(Exception):
    """Stands in for frappe.PermissionError, which frappe answers with HTTP 403."""


class Doc(SimpleNamespace):
    """A frappe Document as far as the guard uses it: .doctype, .get() and .set()."""

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def set(self, key: str, value: Any) -> None:
        setattr(self, key, value)


HEADER_PERSON: Final = "X-CT-On-Behalf-Of"
HEADER_ACTION: Final = "X-CT-Action-Id"
ACTION_ID: Final = "7f3c9a1e-5b2d-4c1a-9e7f-0a1b2c3d4e5f"


@pytest.fixture
def erp(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(
        user=SERVICE,  # frappe.session.user
        conf={},  # frappe.conf
        request=None,  # frappe.local.request
        form_dict={},  # frappe.local.form_dict
        headers={},  # the HTTP request headers, read by frappe.get_request_header
        enabled={"buyer@bpi.example": 1, "clerk@bpi.example": 1, "disabled@bpi.example": 0},
        roles={
            "buyer@bpi.example": ["Purchase User"],
            "clerk@bpi.example": ["Accounts User"],
        },
    )
    frappe = ModuleType("frappe")
    frappe.PermissionError = FakePermissionError  # type: ignore[attr-defined]
    frappe.session = state  # type: ignore[attr-defined]
    frappe.local = state  # type: ignore[attr-defined]
    frappe.conf = state.conf  # type: ignore[attr-defined]
    frappe.db = SimpleNamespace(  # type: ignore[attr-defined]
        get_value=lambda doctype, name, fieldname: state.enabled.get(name)
    )
    frappe.get_roles = lambda user: list(state.roles.get(user, []))  # type: ignore[attr-defined]
    frappe.get_request_header = (  # type: ignore[attr-defined]
        lambda key, default=None: state.headers.get(key, default)
    )
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    return state


def _request(erp: SimpleNamespace, method: str, path: str, **form: Any) -> None:
    erp.request = SimpleNamespace(method=method, path=path)
    erp.form_dict = dict(form)


PO_CREATE: Final = ("POST", "/api/resource/Purchase Order")
BLOCK: Final = ("POST", "/api/resource/Purchase Invoice/ACC-PINV-1")


def test_before_request_leaves_other_users_alone(erp: SimpleNamespace) -> None:
    erp.user = "Administrator"
    _request(erp, *PO_CREATE)
    guard.before_request()


def test_before_request_refuses_a_po_create_without_on_behalf_of(erp: SimpleNamespace) -> None:
    _request(erp, *PO_CREATE)
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_before_request_passes_a_po_create_by_an_enabled_buyer(erp: SimpleNamespace) -> None:
    _request(erp, *PO_CREATE, ct_on_behalf_of="buyer@bpi.example")
    guard.before_request()


def test_before_request_refuses_a_disabled_person(erp: SimpleNamespace) -> None:
    _request(erp, *PO_CREATE, ct_on_behalf_of="disabled@bpi.example")
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_block_invoice_by_an_accounts_user_passes(erp: SimpleNamespace) -> None:
    # frappe passes every form key to block_invoice(**kwargs), so the person travels as a header.
    _request(erp, *BLOCK, run_method="block_invoice", hold_comment="duplicate check")
    erp.headers[HEADER_PERSON] = "clerk@bpi.example"
    guard.before_request()


def test_the_refusal_never_echoes_the_hold_comment_or_the_person(erp: SimpleNamespace) -> None:
    # buyer@ holds Purchase User, which block_invoice does not accept.
    _request(erp, *BLOCK, run_method="block_invoice", hold_comment="SECRET-HOLD-TEXT")
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE
    assert "SECRET-HOLD-TEXT" not in repr(caught.value)
    assert "buyer@bpi.example" not in str(caught.value)


def test_a_person_only_in_the_body_of_a_non_create_is_not_trusted(erp: SimpleNamespace) -> None:
    # The body is not a guard source for block_invoice: no header means no person.
    _request(erp, *BLOCK, run_method="block_invoice", ct_on_behalf_of="clerk@bpi.example")
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_the_header_wins_over_the_body_on_a_create(erp: SimpleNamespace) -> None:
    # The header says clerk (no Purchase role), the body says buyer: the header decides.
    _request(erp, *PO_CREATE, ct_on_behalf_of="buyer@bpi.example")
    erp.headers[HEADER_PERSON] = "clerk@bpi.example"
    with pytest.raises(FakePermissionError):
        guard.before_request()


def test_a_create_falls_back_to_the_body_when_there_is_no_header(erp: SimpleNamespace) -> None:
    _request(erp, *PO_CREATE, ct_on_behalf_of="buyer@bpi.example")
    guard.before_request()


def test_the_guard_never_mutates_form_dict(erp: SimpleNamespace) -> None:
    _request(erp, *PO_CREATE, supplier="ACME", ct_on_behalf_of="buyer@bpi.example")
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    before = dict(erp.form_dict)
    guard.before_request()
    assert erp.form_dict == before


def test_the_service_user_name_comes_from_site_config(erp: SimpleNamespace) -> None:
    erp.conf["ct_service_user"] = "svc@site.example"
    erp.user = "ct-service@ct.localhost"
    _request(erp, *PO_CREATE)
    guard.before_request()  # not the configured service user: untouched
    erp.user = "svc@site.example"
    with pytest.raises(FakePermissionError):
        guard.before_request()


def test_the_default_service_user_is_ct_service(erp: SimpleNamespace) -> None:
    assert DEFAULT_SERVICE_USER == "ct-service@ct.localhost"
    erp.user = "ct-service@ct.localhost"
    _request(erp, *PO_CREATE)
    with pytest.raises(FakePermissionError):
        guard.before_request()


def test_doc_events_refuse_a_service_po_insert_without_on_behalf_of(erp: SimpleNamespace) -> None:
    with pytest.raises(FakePermissionError) as caught:
        guard.before_insert(Doc(doctype="Purchase Order", ct_on_behalf_of=None))
    assert str(caught.value) == REFUSAL_MESSAGE


def test_doc_events_pass_a_po_insert_by_an_enabled_buyer(erp: SimpleNamespace) -> None:
    guard.before_insert(Doc(doctype="Purchase Order", ct_on_behalf_of="buyer@bpi.example"))


def test_doc_events_refuse_a_po_insert_by_a_person_without_the_role(erp: SimpleNamespace) -> None:
    with pytest.raises(FakePermissionError):
        guard.before_insert(Doc(doctype="Purchase Order", ct_on_behalf_of="clerk@bpi.example"))


def test_communication_insert_reads_the_person_from_the_call_when_the_doc_has_none(
    erp: SimpleNamespace,
) -> None:
    # email.make builds the Communication itself, so the person arrives in the call, not the doc.
    erp.form_dict = {"ct_on_behalf_of": "buyer@bpi.example"}
    guard.before_insert(Doc(doctype="Communication"))
    erp.form_dict = {}
    with pytest.raises(FakePermissionError):
        guard.before_insert(Doc(doctype="Communication"))


def test_doc_events_leave_other_doctypes_and_callers_alone(erp: SimpleNamespace) -> None:
    guard.before_insert(Doc(doctype="Supplier"))
    erp.user = "Administrator"
    guard.before_insert(Doc(doctype="Purchase Order"))


DELETE_PO: Final = ("DELETE", "/api/resource/Purchase Order/PO-0001")
CANCEL_PO: Final = ("POST", "/api/resource/Purchase Order/PO-0001")
CLOSE_TODO: Final = ("PUT", "/api/resource/ToDo/TODO-0001")


def _add_purchase_manager(erp: SimpleNamespace) -> None:
    erp.enabled["pm@bpi.example"] = 1
    erp.roles["pm@bpi.example"] = ["Purchase Manager"]


def test_delete_po_by_an_enabled_buyer_passes(erp: SimpleNamespace) -> None:
    _request(erp, *DELETE_PO)
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    guard.before_request()


def test_delete_po_without_on_behalf_of_is_refused(erp: SimpleNamespace) -> None:
    _request(erp, *DELETE_PO)
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_delete_po_by_an_accounts_user_is_refused(erp: SimpleNamespace) -> None:
    _request(erp, *DELETE_PO)
    erp.headers[HEADER_PERSON] = "clerk@bpi.example"
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_cancel_po_needs_a_purchase_manager(erp: SimpleNamespace) -> None:
    _add_purchase_manager(erp)
    _request(erp, *CANCEL_PO, run_method="cancel")
    erp.headers[HEADER_PERSON] = "pm@bpi.example"
    guard.before_request()
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_cancel_po_without_on_behalf_of_is_refused(erp: SimpleNamespace) -> None:
    erp.request = SimpleNamespace(method="POST", path="/api/method/run_doc_method")
    erp.form_dict = {"method": "cancel", "dt": "Purchase Order"}
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_close_todo_by_an_accounts_user_passes_and_a_manager_is_refused(
    erp: SimpleNamespace,
) -> None:
    _add_purchase_manager(erp)
    _request(erp, *CLOSE_TODO)
    erp.headers[HEADER_PERSON] = "clerk@bpi.example"
    guard.before_request()
    erp.headers[HEADER_PERSON] = "pm@bpi.example"
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE


def test_assign_to_remove_without_on_behalf_of_is_refused(erp: SimpleNamespace) -> None:
    _request(erp, "POST", "/api/method/frappe.desk.form.assign_to.remove", doctype="PO")
    with pytest.raises(FakePermissionError):
        guard.before_request()


# -- the custom field that carries the person (custom_fields.py) ---------------


@pytest.fixture
def custom_fields(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Loads projection/custom_fields.py with fake frappe modules, as it imports frappe at top."""
    names = [
        "frappe",
        "frappe.custom",
        "frappe.custom.doctype",
        "frappe.custom.doctype.custom_field",
        "frappe.custom.doctype.custom_field.custom_field",
    ]
    modules = {name: ModuleType(name) for name in names}
    modules["frappe.custom.doctype.custom_field.custom_field"].create_custom_fields = (  # type: ignore[attr-defined]
        lambda *args, **kwargs: None
    )
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("custom_fields_under_test", CUSTOM_FIELDS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _spec(module: ModuleType, doctype: str, fieldname: str) -> dict[str, Any]:
    matches = [s for s in module.CUSTOM_FIELDS[doctype] if s["fieldname"] == fieldname]
    assert len(matches) == 1
    return matches[0]


@pytest.mark.parametrize("doctype", ["Purchase Order", "Purchase Invoice", "Communication"])
def test_on_behalf_of_is_a_writable_data_field(custom_fields: ModuleType, doctype: str) -> None:
    spec = _spec(custom_fields, doctype, "ct_on_behalf_of")
    assert spec["fieldtype"] == "Data"
    assert spec["length"] == 140
    assert spec["read_only"] == 0
    assert spec["no_copy"] == 1
    assert spec["unique"] == 0


def test_on_behalf_of_is_on_exactly_the_three_doctypes(custom_fields: ModuleType) -> None:
    carriers = {
        doctype
        for doctype, specs in custom_fields.CUSTOM_FIELDS.items()
        if any(s["fieldname"] == "ct_on_behalf_of" for s in specs)
    }
    assert carriers == {"Purchase Order", "Purchase Invoice", "Communication"}


def test_the_other_custom_fields_stay_read_only(custom_fields: ModuleType) -> None:
    for doctype, specs in custom_fields.CUSTOM_FIELDS.items():
        for spec in specs:
            if spec["fieldname"] != "ct_on_behalf_of":
                assert spec["read_only"] == 1, (doctype, spec["fieldname"])


# -- the guard reads the person from the header, and the client-method guards (task 5.4c) ----


def test_guard_docstring_no_longer_counts_the_write_methods() -> None:
    assert guard.__doc__ is not None
    assert "five write methods" not in guard.__doc__


def test_frappe_client_cancel_delete_and_submit_are_guarded_for_a_purchase_order(
    erp: SimpleNamespace,
) -> None:
    _request(erp, "POST", "/api/method/frappe.client.cancel", doctype="Purchase Order", name="PO-1")
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()  # cancel needs a Purchase Manager
    assert str(caught.value) == REFUSAL_MESSAGE
    _add_purchase_manager(erp)
    erp.headers[HEADER_PERSON] = "pm@bpi.example"
    guard.before_request()


def test_frappe_client_delete_of_a_po_needs_a_purchase_role(erp: SimpleNamespace) -> None:
    _request(erp, "POST", "/api/method/frappe.client.delete", doctype="Purchase Order", name="PO-1")
    erp.headers[HEADER_PERSON] = "clerk@bpi.example"
    with pytest.raises(FakePermissionError):
        guard.before_request()
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    guard.before_request()


def test_frappe_client_submit_of_a_po_is_an_approval(erp: SimpleNamespace) -> None:
    doc = json.dumps({"doctype": "Purchase Order", "name": "PO-1"})
    _request(erp, "POST", "/api/method/frappe.client.submit", doc=doc)
    erp.headers[HEADER_PERSON] = "buyer@bpi.example"
    with pytest.raises(FakePermissionError):
        guard.before_request()  # approval needs a Purchase Manager
    _add_purchase_manager(erp)
    erp.headers[HEADER_PERSON] = "pm@bpi.example"
    guard.before_request()


def test_frappe_client_calls_on_other_doctypes_pass_untouched(erp: SimpleNamespace) -> None:
    _request(erp, "POST", "/api/method/frappe.client.cancel", doctype="Purchase Invoice", name="A")
    guard.before_request()
    _request(erp, "POST", "/api/method/frappe.client.delete", doctype="Communication", name="C")
    guard.before_request()
    _request(erp, "POST", "/api/method/frappe.client.submit", doc={"doctype": "Purchase Invoice"})
    guard.before_request()


def test_a_create_is_recognised_by_its_route_only() -> None:
    assert guard.is_create("POST", "/api/resource/Purchase Order")
    assert guard.is_create("POST", "/api/resource/Purchase%20Order/")
    assert not guard.is_create("POST", "/api/resource/Purchase Order/PO-1")
    assert not guard.is_create("GET", "/api/resource/Purchase Order")
    assert not guard.is_create("POST", "/api/method/frappe.core.doctype.communication.email.make")


def test_stamp_values_sets_both_fields_on_a_po_and_a_communication_from_the_headers() -> None:
    headers = {HEADER_PERSON: "buyer@bpi.example", HEADER_ACTION: ACTION_ID}
    expected = {"ct_on_behalf_of": "buyer@bpi.example", "ct_action_id": ACTION_ID}
    assert guard.stamp_values("Purchase Order", headers) == expected
    assert guard.stamp_values("Communication", headers) == expected


@pytest.mark.parametrize("doctype", ["Purchase Invoice", "Supplier", "ToDo"])
def test_stamp_values_stamps_nothing_on_other_doctypes(doctype: str) -> None:
    headers = {HEADER_PERSON: "buyer@bpi.example", HEADER_ACTION: ACTION_ID}
    assert guard.stamp_values(doctype, headers) == {}


def test_stamp_values_skips_missing_or_blank_headers() -> None:
    assert guard.stamp_values("Purchase Order", {}) == {}
    assert guard.stamp_values(
        "Purchase Order", {HEADER_PERSON: "  ", HEADER_ACTION: ACTION_ID}
    ) == {"ct_action_id": ACTION_ID}
    assert guard.stamp_values("Communication", {HEADER_PERSON: " buyer@bpi.example "}) == {
        "ct_on_behalf_of": "buyer@bpi.example"
    }


def test_before_insert_stamps_the_communication_from_the_headers_in_the_same_insert(
    erp: SimpleNamespace,
) -> None:
    # email.make builds the Communication itself: the stamp must come from the request headers.
    erp.request = SimpleNamespace(method="POST", path="/api/method/email.make")
    erp.headers = {HEADER_PERSON: "buyer@bpi.example", HEADER_ACTION: ACTION_ID}
    comm = Doc(doctype="Communication")
    guard.before_insert(comm)
    assert comm.ct_on_behalf_of == "buyer@bpi.example"
    assert comm.ct_action_id == ACTION_ID


def test_before_insert_stamps_a_po_and_keeps_a_field_that_is_already_set(
    erp: SimpleNamespace,
) -> None:
    erp.request = SimpleNamespace(method="POST", path="/api/resource/Purchase Order")
    erp.headers = {HEADER_PERSON: "buyer@bpi.example", HEADER_ACTION: ACTION_ID}
    po = Doc(doctype="Purchase Order", ct_action_id="already-set-by-the-body")
    guard.before_insert(po)
    assert po.ct_on_behalf_of == "buyer@bpi.example"
    assert po.ct_action_id == "already-set-by-the-body"


def test_before_insert_refuses_before_it_stamps(erp: SimpleNamespace) -> None:
    erp.request = SimpleNamespace(method="POST", path="/api/method/email.make")
    erp.headers = {HEADER_ACTION: ACTION_ID}  # no person anywhere
    comm = Doc(doctype="Communication")
    with pytest.raises(FakePermissionError):
        guard.before_insert(comm)
    assert not hasattr(comm, "ct_action_id")


def test_before_insert_does_not_stamp_for_other_callers(erp: SimpleNamespace) -> None:
    erp.user = "Administrator"
    erp.request = SimpleNamespace(method="POST", path="/api/resource/Purchase Order")
    erp.headers = {HEADER_PERSON: "buyer@bpi.example", HEADER_ACTION: ACTION_ID}
    po = Doc(doctype="Purchase Order")
    guard.before_insert(po)
    assert not hasattr(po, "ct_action_id")


# -- the Communication lookup is a read, so the guard does not block it (lead decision A) -------

FIND_COMMUNICATION: Final = ("POST", "/api/method/ct_hooks.api.find_communication")


def test_the_communication_lookup_method_is_not_guarded() -> None:
    assert operation_of(*FIND_COMMUNICATION, {"action_id": "act.ct.1"}) is None
    spy = Spy()
    assert decide(None, SERVICE, SERVICE, None, spy) == Decision(True, "not_guarded")
    assert spy.asked == []


def test_the_service_user_may_call_the_communication_lookup_without_a_person(
    erp: SimpleNamespace,
) -> None:
    _request(erp, *FIND_COMMUNICATION, action_id="act.ct.1")
    guard.before_request()
