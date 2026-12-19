"""Write guard for the action service's ERPNext calls (Phase 5, task 5.3, DESIGN section 7 step 4).

When the session user is the service user (site config `ct_service_user`, default
`ct-service@ct.localhost`), each guarded write of the action catalogue (the operations in
ROLES_BY_OP) must name an enabled ERPNext user who holds a role allowed for that operation. The
person comes from the `X-CT-On-Behalf-Of` request header; a create may also carry it in the body.
Anything else from the service user is refused with one fixed message. Every other caller is
untouched. A new Purchase Order or Communication from the service user is stamped with
`ct_on_behalf_of` and `ct_action_id` from the request headers, in the same insert, so a retry can
find it.

decide(), operation_of(), is_create() and stamp_values() are pure: no frappe import, so the host
tests run with plain pytest. The frappe adapter (before_request, before_insert) imports frappe
inside each function, so this module loads without a bench. The guard never mutates form_dict.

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
ACTION_ID_KEY: Final[str] = "ct_action_id"
# The request headers ErpClient sends on every write. frappe passes form keys to run_method as
# kwargs, so the guard identity cannot travel in the body of a method call.
HEADER_ON_BEHALF_OF: Final[str] = "X-CT-On-Behalf-Of"
HEADER_ACTION_ID: Final[str] = "X-CT-Action-Id"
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
    "po.delete": frozenset({"Purchase User", "Purchase Manager"}),
    "po.cancel": frozenset({"Purchase Manager"}),
    "todo.close": frozenset({"Purchase User", "Accounts User"}),
}

RESOURCE_PREFIX: Final[str] = "/api/resource/"
METHOD_PREFIX: Final[str] = "/api/method/"
APPLY_WORKFLOW: Final[str] = "frappe.model.workflow.apply_workflow"
RUN_DOC_METHOD: Final[str] = "run_doc_method"
PURCHASE_ORDER: Final[str] = "Purchase Order"
TODO: Final[str] = "ToDo"

# (doctype, run_method) for hold and release on a Purchase Invoice, and cancel on a Purchase Order.
RUN_METHOD_OPS: Final[dict[tuple[str, str], str]] = {
    ("Purchase Invoice", "block_invoice"): "invoice.block",
    ("Purchase Invoice", "unblock_invoice"): "invoice.unblock",
    ("Purchase Order", "cancel"): "po.cancel",
}
METHOD_OPS: Final[dict[str, str]] = {
    "erpnext.buying.doctype.purchase_order.purchase_order.update_status": "po.update_status",
    "frappe.core.doctype.communication.email.make": "communication.send",
    "frappe.desk.form.assign_to.add": "assign_to.add",
    "frappe.desk.form.assign_to.remove": "todo.close",
}
# Creates checked by doc_events (before_insert), by doctype.
DOC_INSERT_OPS: Final[dict[str, str]] = {
    "Purchase Order": "po.create",
    "Communication": "communication.insert",
}
# Documents that get the two guard fields stamped from the headers on insert.
STAMPED_DOCTYPES: Final[frozenset[str]] = frozenset({"Purchase Order", "Communication"})
# frappe.client methods that act on a Purchase Order named in their arguments (`doc` for submit,
# `doctype` for cancel and delete). Any other doctype passes untouched.
CLIENT_SUBMIT: Final[str] = "frappe.client.submit"
CLIENT_PO_OPS: Final[dict[str, str]] = {
    "frappe.client.cancel": "po.cancel",
    "frappe.client.delete": "po.delete",
    CLIENT_SUBMIT: "po.approve",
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


def is_create(http_method: str, path: str) -> bool:
    """True for POST /api/resource/<doctype> with no document name: a create."""
    route = unquote(path)
    if http_method.upper() != "POST" or not route.startswith(RESOURCE_PREFIX):
        return False
    doctype, _, name = route[len(RESOURCE_PREFIX) :].strip("/").partition("/")
    return bool(doctype) and not name


def stamp_values(doctype: str, headers: Mapping[str, str | None]) -> dict[str, str]:
    """The guard fields to set on a new document of a stamped doctype, from the request headers.

    A missing or blank header is skipped. The adapter sets a field only when the document's own
    value is empty, so a value the caller already put in the insert is kept.
    """
    if doctype not in STAMPED_DOCTYPES:
        return {}
    values: dict[str, str] = {}
    person = _header_value(headers.get(HEADER_ON_BEHALF_OF))
    action = _header_value(headers.get(HEADER_ACTION_ID))
    if person is not None:
        values[ON_BEHALF_KEY] = person
    if action is not None:
        values[ACTION_ID_KEY] = action
    return values


def _header_value(value: str | None) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _resource_op(verb: str, rest: str, form: Mapping[str, Any]) -> str | None:
    doctype, _, name = rest.strip("/").partition("/")
    if verb == "POST" and doctype == PURCHASE_ORDER and not name:
        return "po.create"
    if verb == "DELETE" and doctype == PURCHASE_ORDER:
        return "po.delete"
    if verb == "PUT" and doctype == TODO:
        return "todo.close"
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
        # Any run_doc_method on a ToDo is a status change of a task: guarded, fails closed.
        if dt == TODO:
            return "todo.close"
        if isinstance(dt, str) and isinstance(method, str):
            return RUN_METHOD_OPS.get((dt, method))
        return None
    if dotted in CLIENT_PO_OPS:
        doctype = _doctype_of(form.get("doc")) if dotted == CLIENT_SUBMIT else form.get("doctype")
        return CLIENT_PO_OPS[dotted] if doctype == PURCHASE_ORDER else None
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

    Registered as an auth hook (hooks.auth_hooks): frappe calls it from validate_auth, after the API
    key or token has set the session user. As a before_request hook it saw Guest and never refused.
    frappe runs it for HTTP requests only. Other callers return at once.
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
    # The header decides. A create may carry the person in its body instead (its doc field).
    person = _request_header(HEADER_ON_BEHALF_OF)
    if person is None and is_create(request.method, request.path):
        person = _text(form.get(ON_BEHALF_KEY))
    decision = decide(op, session_user, service_user, person, _erp_roles_of)
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)


def before_insert(doc: Any, method: str | None = None) -> None:
    """Refuse a guarded create by the service user without a valid person, then stamp it.

    The person is the header first, then the document's own field, then the call's form (a create
    from a body). After the check passes, the two guard fields are set from the headers, only where
    the document has none, so the stamp is part of this same insert. email.make builds its
    Communication itself: the headers come from the call that before_request has already checked.
    """
    import frappe

    service_user = _service_user()
    session_user = frappe.session.user
    if session_user != service_user:
        return
    op = DOC_INSERT_OPS.get(doc.doctype)
    header_person = _request_header(HEADER_ON_BEHALF_OF)
    on_behalf_of = (
        header_person
        or _text(doc.get(ON_BEHALF_KEY))
        or _text(frappe.local.form_dict.get(ON_BEHALF_KEY))
    )
    decision = decide(op, session_user, service_user, on_behalf_of, _erp_roles_of)
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)
    headers = {
        HEADER_ON_BEHALF_OF: header_person,
        HEADER_ACTION_ID: _request_header(HEADER_ACTION_ID),
    }
    for fieldname, value in stamp_values(doc.doctype, headers).items():
        if not doc.get(fieldname):
            doc.set(fieldname, value)


def _request_header(name: str) -> str | None:
    """A request header, stripped. None outside an HTTP request (for example a bench job)."""
    import frappe

    if getattr(frappe.local, "request", None) is None:
        return None
    return _header_value(frappe.get_request_header(name))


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
