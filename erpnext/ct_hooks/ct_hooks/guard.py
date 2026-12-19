"""Write guard for the action service's ERPNext calls (Phase 5, task 5.3, DESIGN section 7 step 4).

When the session user is the service user (site config `ct_service_user`, default
`ct-service@ct.localhost`), the
five write methods of the action catalogue must name, in `ct_on_behalf_of`, an enabled ERPNext user
who holds a role allowed for that method. Anything else from the service user is refused with one
fixed message. Every other caller is untouched.

decide() and operation_of() are pure: no frappe import, so the host tests run with plain pytest. The
frappe adapter (before_request, before_insert) imports frappe inside each function, so this module
loads without a bench.

Nothing here logs or raises with the API key, the API secret or the hold_comment text.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import unquote

SERVICE_USER_KEY: Final[str] = "ct_service_user"
DEFAULT_SERVICE_USER: Final[str] = "ct-service@ct.localhost"
ON_BEHALF_KEY: Final[str] = "ct_on_behalf_of"
REFUSAL_MESSAGE: Final[str] = (
    "Control Tower write refused: the on-behalf-of user is missing, not enabled, "
    "or lacks the role this action needs."
)

# Reason codes. Only these leave decide(); they never carry caller input.
NOT_SERVICE_USER: Final[str] = "not_service_user"
NOT_GUARDED: Final[str] = "not_guarded"
ALLOWED: Final[str] = "allowed"
ON_BEHALF_OF_MISSING: Final[str] = "on_behalf_of_missing"
NOT_ENABLED: Final[str] = "on_behalf_of_not_enabled"
ROLE_MISSING: Final[str] = "role_missing"

# Operation -> roles that may have it done on their behalf (DESIGN section 7 catalogue).
ROLES_BY_OP: Final[dict[str, frozenset[str]]] = {
    "invoice.block": frozenset({"Accounts User", "Accounts Manager"}),
    "invoice.unblock": frozenset({"Accounts User", "Accounts Manager"}),
    "po.create": frozenset({"Purchase User", "Purchase Manager"}),
    "po.approve": frozenset({"Purchase Manager"}),
    "po.update_status": frozenset({"Purchase Manager"}),
    "communication.send": frozenset({"Purchase User", "Accounts User"}),
    "communication.insert": frozenset({"Purchase User", "Accounts User"}),
    "assign_to.add": frozenset({"Purchase User", "Accounts User"}),
}

RESOURCE_PREFIX: Final[str] = "/api/resource/"
METHOD_PREFIX: Final[str] = "/api/method/"
APPLY_WORKFLOW: Final[str] = "frappe.model.workflow.apply_workflow"
RUN_DOC_METHOD: Final[str] = "run_doc_method"
PURCHASE_ORDER: Final[str] = "Purchase Order"

# (doctype, run_method) for hold and release on a Purchase Invoice.
RUN_METHOD_OPS: Final[dict[tuple[str, str], str]] = {
    ("Purchase Invoice", "block_invoice"): "invoice.block",
    ("Purchase Invoice", "unblock_invoice"): "invoice.unblock",
}
METHOD_OPS: Final[dict[str, str]] = {
    "erpnext.buying.doctype.purchase_order.purchase_order.update_status": "po.update_status",
    "frappe.core.doctype.communication.email.make": "communication.send",
    "frappe.desk.form.assign_to.add": "assign_to.add",
}
# Creates checked by doc_events (before_insert), by doctype.
DOC_INSERT_OPS: Final[dict[str, str]] = {
    "Purchase Order": "po.create",
    "Communication": "communication.insert",
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason_code: str


def decide(
    op: str | None,
    session_user: str | None,
    service_user: str,
    on_behalf_of: str | None,
    roles_of: Callable[[str], frozenset[str] | None],
) -> Decision:
    """Allow or refuse one call. `roles_of` returns the roles of an enabled user, None otherwise.

    Calls by anyone but the service user pass. So do operations that are not guarded.
    """
    if session_user != service_user:
        return Decision(True, NOT_SERVICE_USER)
    if op not in ROLES_BY_OP:
        return Decision(True, NOT_GUARDED)
    person = (on_behalf_of or "").strip()
    if not person:
        return Decision(False, ON_BEHALF_OF_MISSING)
    roles = roles_of(person)
    if roles is None:
        return Decision(False, NOT_ENABLED)
    if roles.isdisjoint(ROLES_BY_OP[op]):
        return Decision(False, ROLE_MISSING)
    return Decision(True, ALLOWED)


def operation_of(http_method: str, path: str, form: Mapping[str, Any]) -> str | None:
    """The guarded operation of one request, or None when it is not one of the guarded writes."""
    verb = http_method.upper()
    route = unquote(path)
    if route.startswith(RESOURCE_PREFIX):
        return _resource_op(verb, route[len(RESOURCE_PREFIX) :], form)
    if route.startswith(METHOD_PREFIX):
        return _method_op(route[len(METHOD_PREFIX) :].strip("/"), form)
    return None


def _resource_op(verb: str, rest: str, form: Mapping[str, Any]) -> str | None:
    doctype, _, name = rest.strip("/").partition("/")
    if verb == "POST" and doctype == PURCHASE_ORDER and not name:
        return "po.create"
    if verb in {"POST", "PUT"} and name:
        run_method = form.get("run_method")
        if isinstance(run_method, str):
            return RUN_METHOD_OPS.get((doctype, run_method))
    return None


def _method_op(dotted: str, form: Mapping[str, Any]) -> str | None:
    if dotted == APPLY_WORKFLOW:
        doctype = _doctype_of(form.get("doc"))
        # An unreadable doc fails closed: it is guarded as a Purchase Order approval.
        if doctype is None or doctype == PURCHASE_ORDER:
            return "po.approve"
        return None
    if dotted == RUN_DOC_METHOD:
        dt = form.get("dt")
        method = form.get("method")
        if isinstance(dt, str) and isinstance(method, str):
            return RUN_METHOD_OPS.get((dt, method))
        return None
    return METHOD_OPS.get(dotted)


def _doctype_of(doc: object) -> str | None:
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError:
            return None
    if isinstance(doc, Mapping):
        value = doc.get("doctype")
        return value if isinstance(value, str) else None
    return None


# -- frappe adapter (imports frappe inside each function) ----------------------


def before_request() -> None:
    """Refuse a guarded write by the service user that names no valid on-behalf-of person.

    frappe runs this for HTTP requests only, before the handler. Other callers return at once.
    """
    import frappe

    service_user = _service_user()
    session_user = frappe.session.user
    if session_user != service_user:
        return
    request = getattr(frappe.local, "request", None)
    if request is None:
        return
    form = frappe.local.form_dict
    op = operation_of(request.method, request.path, form)
    decision = decide(op, session_user, service_user, _text(form.get(ON_BEHALF_KEY)), _erp_roles_of)
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)


def before_insert(doc: Any, method: str | None = None) -> None:
    """Refuse a create of a guarded doctype by the service user without a valid person.

    The person is read from the document. email.make builds its Communication itself, so for that
    insert the person is read from the call, which before_request has already checked.
    """
    import frappe

    service_user = _service_user()
    session_user = frappe.session.user
    if session_user != service_user:
        return
    op = DOC_INSERT_OPS.get(doc.doctype)
    on_behalf_of = _text(doc.get(ON_BEHALF_KEY)) or _text(frappe.local.form_dict.get(ON_BEHALF_KEY))
    decision = decide(op, session_user, service_user, on_behalf_of, _erp_roles_of)
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)


def _service_user() -> str:
    import frappe

    return str(frappe.conf.get(SERVICE_USER_KEY) or DEFAULT_SERVICE_USER)


def _erp_roles_of(user: str) -> frozenset[str] | None:
    import frappe

    if not frappe.db.get_value("User", user, "enabled"):
        return None
    return frozenset(frappe.get_roles(user))


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None
