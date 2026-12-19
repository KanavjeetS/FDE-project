"""Host tests for the Purchase Invoice controller override (task S, ct_hooks/overrides.py).

frappe builds the Purchase Invoice controller from hooks.override_doctype_class. block_invoice,
unblock_invoice and change_release_date write the hold fields with db_set, so no validate hook runs
for them: the override runs the guard before ERPNext's method. frappe and erpnext are faked here, as
test_guard.py fakes frappe: the ERPNext base class is a stand-in that records each call.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.guard import REFUSAL_MESSAGE  # noqa: E402

OVERRIDES_PATH: Final = CT_HOOKS_ROOT / "ct_hooks" / "overrides.py"
SERVICE: Final = "ct-service@ct.localhost"
HEADER_PERSON: Final = "X-CT-On-Behalf-Of"
ERPNEXT_PI_MODULE: Final = "erpnext.accounts.doctype.purchase_invoice.purchase_invoice"
ROUTE: Final = SimpleNamespace(
    method="POST",
    path="/api/v2/document/Purchase Invoice/ACC-PINV-1/method/block_invoice",
)


class FakePermissionError(Exception):
    """Stands in for frappe.PermissionError, which frappe answers with HTTP 403."""


@pytest.fixture
def pi_env(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(
        user=SERVICE,  # frappe.session.user
        conf={},  # frappe.conf
        request=None,  # frappe.local.request
        form_dict={},  # frappe.local.form_dict
        headers={},  # read by frappe.get_request_header
        enabled={"clerk@bpi.example": 1, "buyer@bpi.example": 1},
        roles={
            "clerk@bpi.example": ["Accounts User"],
            "buyer@bpi.example": ["Purchase User"],
        },
        calls=[],  # what the ERPNext base class was asked to do
    )

    def whitelist(allow_guest: bool = False, xss_safe: bool = False, methods: Any = None) -> Any:
        def decorate(fn: Any) -> Any:
            fn.allowed_http_methods = tuple(methods or ("GET", "POST", "PUT", "DELETE", "QUERY"))
            return fn

        return decorate

    frappe = ModuleType("frappe")
    frappe.PermissionError = FakePermissionError  # type: ignore[attr-defined]
    frappe.whitelist = whitelist  # type: ignore[attr-defined]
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

    base = _erpnext_stand_in(state.calls)
    for name in (
        "erpnext",
        "erpnext.accounts",
        "erpnext.accounts.doctype",
        "erpnext.accounts.doctype.purchase_invoice",
    ):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    pi_module = ModuleType(ERPNEXT_PI_MODULE)
    pi_module.PurchaseInvoice = base  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, ERPNEXT_PI_MODULE, pi_module)

    spec = importlib.util.spec_from_file_location("overrides_under_test", OVERRIDES_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return SimpleNamespace(state=state, base=base, cls=module.CTPurchaseInvoice)


def _erpnext_stand_in(calls: list[tuple[str, dict[str, Any]]]) -> type:
    """The ERPNext PurchaseInvoice: each hold method records its call and returns a marker."""

    class PurchaseInvoice:
        def __init__(self) -> None:
            self.name = "ACC-PINV-1"

        def block_invoice(self, hold_comment: Any = None, release_date: Any = None) -> str:
            calls.append(("block_invoice", {"hold_comment": hold_comment}))
            return "blocked"

        def unblock_invoice(self) -> str:
            calls.append(("unblock_invoice", {}))
            return "unblocked"

        def change_release_date(self, release_date: Any = None) -> str:
            calls.append(("change_release_date", {"release_date": release_date}))
            return "rescheduled"

    return PurchaseInvoice


def _as(state: SimpleNamespace, person: str | None) -> None:
    state.user = SERVICE
    state.request = ROUTE
    state.headers = {} if person is None else {HEADER_PERSON: person}


def test_the_override_extends_the_erpnext_purchase_invoice(pi_env: SimpleNamespace) -> None:
    assert issubclass(pi_env.cls, pi_env.base)


def test_block_invoice_without_a_person_is_refused_before_erpnext_runs(
    pi_env: SimpleNamespace,
) -> None:
    _as(pi_env.state, None)
    with pytest.raises(FakePermissionError) as caught:
        pi_env.cls().block_invoice(hold_comment="SECRET-HOLD-TEXT")
    assert str(caught.value) == REFUSAL_MESSAGE
    assert "SECRET-HOLD-TEXT" not in str(caught.value)
    assert pi_env.state.calls == []


def test_block_invoice_by_a_buyer_is_refused(pi_env: SimpleNamespace) -> None:
    _as(pi_env.state, "buyer@bpi.example")
    with pytest.raises(FakePermissionError) as caught:
        pi_env.cls().block_invoice(hold_comment="dup")
    assert str(caught.value) == REFUSAL_MESSAGE
    assert pi_env.state.calls == []


def test_block_invoice_by_a_clerk_runs_erpnext_with_its_arguments(
    pi_env: SimpleNamespace,
) -> None:
    _as(pi_env.state, "clerk@bpi.example")
    assert pi_env.cls().block_invoice(hold_comment="dup", release_date=None) == "blocked"
    assert pi_env.state.calls == [("block_invoice", {"hold_comment": "dup"})]


def test_unblock_invoice_is_guarded_the_same_way(pi_env: SimpleNamespace) -> None:
    _as(pi_env.state, None)
    with pytest.raises(FakePermissionError):
        pi_env.cls().unblock_invoice()
    _as(pi_env.state, "buyer@bpi.example")
    with pytest.raises(FakePermissionError):
        pi_env.cls().unblock_invoice()
    assert pi_env.state.calls == []
    _as(pi_env.state, "clerk@bpi.example")
    assert pi_env.cls().unblock_invoice() == "unblocked"


def test_change_release_date_is_guarded_the_same_way(pi_env: SimpleNamespace) -> None:
    _as(pi_env.state, "buyer@bpi.example")
    with pytest.raises(FakePermissionError):
        pi_env.cls().change_release_date(release_date="2026-02-01")
    assert pi_env.state.calls == []
    _as(pi_env.state, "clerk@bpi.example")
    assert pi_env.cls().change_release_date(release_date="2026-02-01") == "rescheduled"


def test_a_disabled_or_unknown_person_is_refused(pi_env: SimpleNamespace) -> None:
    _as(pi_env.state, "ghost@bpi.example")
    with pytest.raises(FakePermissionError):
        pi_env.cls().block_invoice()
    assert pi_env.state.calls == []


def test_a_background_job_as_the_service_user_is_refused(pi_env: SimpleNamespace) -> None:
    _as(pi_env.state, "clerk@bpi.example")
    pi_env.state.request = None  # no HTTP request, so no header: fail closed
    with pytest.raises(FakePermissionError):
        pi_env.cls().block_invoice()
    assert pi_env.state.calls == []


def test_other_callers_reach_erpnext_untouched(pi_env: SimpleNamespace) -> None:
    pi_env.state.user = "Administrator"
    pi_env.state.request = None
    assert pi_env.cls().block_invoice(hold_comment="x") == "blocked"
    assert pi_env.state.calls == [("block_invoice", {"hold_comment": "x"})]


def test_the_overrides_keep_erpnext_post_only(pi_env: SimpleNamespace) -> None:
    for name in ("block_invoice", "unblock_invoice", "change_release_date"):
        assert getattr(pi_env.cls, name).allowed_http_methods == ("POST",), name


def test_hooks_register_the_override() -> None:
    from ct_hooks import hooks

    assert hooks.override_doctype_class == {
        "Purchase Invoice": "ct_hooks.overrides.CTPurchaseInvoice",
    }
    module_name, _, class_name = hooks.override_doctype_class["Purchase Invoice"].rpartition(".")
    assert (module_name, class_name) == ("ct_hooks.overrides", "CTPurchaseInvoice")
