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
        ("POST", "/api/method/frappe.client.get_list", {"doctype": "Purchase Order"}, None),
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
    assert hooks.before_request == ["ct_hooks.guard.before_request"]
    assert hooks.doc_events == {
        "Purchase Order": {"before_insert": "ct_hooks.guard.before_insert"},
        "Communication": {"before_insert": "ct_hooks.guard.before_insert"},
    }


def test_every_hook_path_resolves_to_a_callable() -> None:
    from ct_hooks import hooks

    paths = list(hooks.before_request)
    for handlers in hooks.doc_events.values():
        paths.extend(handlers.values())
    for dotted in paths:
        module_name, _, attr = dotted.rpartition(".")
        assert callable(getattr(importlib.import_module(module_name), attr)), dotted


# -- the frappe adapter, against fake frappe modules ---------------------------


class FakePermissionError(Exception):
    """Stands in for frappe.PermissionError, which frappe answers with HTTP 403."""


class Doc(SimpleNamespace):
    """A frappe Document as far as the guard uses it: .doctype and .get()."""

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


@pytest.fixture
def erp(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(
        user=SERVICE,  # frappe.session.user
        conf={},  # frappe.conf
        request=None,  # frappe.local.request
        form_dict={},  # frappe.local.form_dict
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
    _request(
        erp,
        *BLOCK,
        run_method="block_invoice",
        hold_comment="duplicate check",
        ct_on_behalf_of="clerk@bpi.example",
    )
    guard.before_request()


def test_the_refusal_never_echoes_the_hold_comment_or_the_person(erp: SimpleNamespace) -> None:
    # buyer@ holds Purchase User, which block_invoice does not accept.
    _request(
        erp,
        *BLOCK,
        run_method="block_invoice",
        hold_comment="SECRET-HOLD-TEXT",
        ct_on_behalf_of="buyer@bpi.example",
    )
    with pytest.raises(FakePermissionError) as caught:
        guard.before_request()
    assert str(caught.value) == REFUSAL_MESSAGE
    assert "SECRET-HOLD-TEXT" not in repr(caught.value)
    assert "buyer@bpi.example" not in str(caught.value)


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
