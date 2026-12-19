"""Write guard for the action service's ERPNext calls (Phase 5 task 5.3, task S; DESIGN section 7).

When the session user is the service user (site config `ct_service_user`, default
`ct-service@ct.localhost`), each guarded write must name, in the `X-CT-On-Behalf-Of` request header,
an enabled ERPNext user who holds a role allowed for that operation. Anything else from the service
user is refused with one fixed message. Every other caller is untouched.

The guard has two layers. The route layer (before_request, an auth hook) maps one request to its
operation. /api, /api/v1 and /api/v2 are read alike, and a run_doc_method call is resolved from
`dt` or else from `docs`. The document layer (doc_events, and the Purchase Invoice controller
override in overrides.py) checks what one save, submit, cancel or delete really changes, whatever
route reached it. The document layer is the one that holds: a route can reach a document by a path
the route layer does not name, and block_invoice writes with db_set, which runs no validate hook.

A target the route layer cannot read, for a guarded method name, fails closed. A save by the service
user with no request (a bench job) that changes a guarded field fails closed too: there is no header
to check. A new Purchase Order or Communication from the service user is stamped with
`ct_on_behalf_of` and `ct_action_id` from the headers, in the same insert, overwriting anything the
body carried. The insert is refused unless both headers are present and the action id is well
formed.

The pure part (decide, operation_of, ops_for_save, action_id_is_valid, stamp_values) has no frappe
import, so the host tests run with plain pytest. The frappe adapters import frappe inside each
function, so this module loads without a bench. The guard never mutates form_dict.

Nothing here logs or raises with the API key, the API secret or the hold_comment text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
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
UNRESOLVED_TARGET: Final[str] = "unresolved_target"
# Pseudo-operation: a guarded method whose target cannot be read. Always refused.
UNRESOLVED_OP: Final[str] = "unresolved"

# Operation -> roles that may have it done on their behalf (DESIGN section 7 catalogue).
# invoice.approve (submit or cancel of a Purchase Invoice) is not in the catalogue: the service
# never does it, so only an Accounts Manager may, and the approval is refused otherwise.
ROLES_BY_OP: Final[dict[str, frozenset[str]]] = {
    "invoice.block": frozenset({"Accounts User", "Accounts Manager"}),
    "invoice.unblock": frozenset({"Accounts User", "Accounts Manager"}),
    "invoice.approve": frozenset({"Accounts Manager"}),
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

# Route prefixes, longest first. /api/v1 and /api/v2 are the same routes as /api.
API_PREFIXES: Final[tuple[tuple[str, str], ...]] = (
    ("/api/v2/", "v2"),
    ("/api/v1/", "v1"),
    ("/api/", "v1"),
)
PURCHASE_ORDER: Final[str] = "Purchase Order"
PURCHASE_INVOICE: Final[str] = "Purchase Invoice"
TODO: Final[str] = "ToDo"
COMMUNICATION: Final[str] = "Communication"
APPLY_WORKFLOW: Final[str] = "frappe.model.workflow.apply_workflow"
RUN_DOC_METHOD_NAMES: Final[frozenset[str]] = frozenset(
    {"run_doc_method", "frappe.handler.run_doc_method"}
)
KNOWN_DOCTYPES: Final[frozenset[str]] = frozenset(
    {PURCHASE_ORDER, PURCHASE_INVOICE, TODO, COMMUNICATION}
)
WRITE_VERBS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH"})
# A document method in the path: /document/<doctype>/<name>/method/<method> (api v2).
DOC_METHOD_PATH: Final = re.compile(
    r"(?P<doctype>[^/]+)/(?P<name>[^/].*?)/method/(?P<method>[^/]+)"
)
ACTION_ID_PATTERN: Final = re.compile(r"act\.ct\.[A-Za-z0-9._@-]{1,190}")

# (doctype, run_method) for hold, release, reschedule and cancel. Any run_doc_method method with
# these names is guarded; the document layer checks the same change again.
RUN_METHOD_OPS: Final[dict[tuple[str, str], str]] = {
    (PURCHASE_INVOICE, "block_invoice"): "invoice.block",
    (PURCHASE_INVOICE, "unblock_invoice"): "invoice.unblock",
    (PURCHASE_INVOICE, "change_release_date"): "invoice.block",
    (PURCHASE_ORDER, "cancel"): "po.cancel",
}
# Method names that are guarded wherever they are called. A target the guard cannot read, with one
# of these names, fails closed.
GUARDED_RUN_METHODS: Final[frozenset[str]] = frozenset(
    {"block_invoice", "unblock_invoice", "change_release_date", "cancel", "submit"}
)
METHOD_OPS: Final[dict[str, str]] = {
    "erpnext.buying.doctype.purchase_order.purchase_order.update_status": "po.update_status",
    "frappe.core.doctype.communication.email.make": "communication.send",
    "frappe.desk.form.assign_to.add": "assign_to.add",
    "frappe.desk.form.assign_to.remove": "todo.close",
}
# Creates checked by doc_events (before_insert), by doctype.
DOC_INSERT_OPS: Final[dict[str, str]] = {
    PURCHASE_ORDER: "po.create",
    COMMUNICATION: "communication.insert",
}
# Documents that get the two guard fields stamped from the headers on insert.
STAMPED_DOCTYPES: Final[frozenset[str]] = frozenset({PURCHASE_ORDER, COMMUNICATION})
# frappe.client methods that act on a Purchase Order named in their arguments (`doc` for submit,
# `doctype` for cancel and delete). Any other doctype passes untouched.
CLIENT_SUBMIT: Final[str] = "frappe.client.submit"
CLIENT_PO_OPS: Final[dict[str, str]] = {
    "frappe.client.cancel": "po.cancel",
    "frappe.client.delete": "po.delete",
    CLIENT_SUBMIT: "po.approve",
}
# The module of each doctype's controller, for api v2 /method/<doctype>/<method>.
V2_CONTROLLER_MODULES: Final[dict[str, str]] = {
    PURCHASE_ORDER: "erpnext.buying.doctype.purchase_order.purchase_order",
    PURCHASE_INVOICE: "erpnext.accounts.doctype.purchase_invoice.purchase_invoice",
    COMMUNICATION: "frappe.core.doctype.communication.communication",
    TODO: "frappe.desk.doctype.todo.todo",
}
# The last name of every guarded dotted method. An unknown doctype with one of these fails closed.
GUARDED_LEAF_NAMES: Final[frozenset[str]] = frozenset(
    {
        "update_status",
        "make",
        "add",
        "remove",
        "apply_workflow",
        "run_doc_method",
        "cancel",
        "delete",
        "submit",
        "block_invoice",
        "unblock_invoice",
        "change_release_date",
    }
)

# -- document layer tables -----------------------------------------------------

# docstatus after a save -> operation. 1 is a submit, 2 a cancel.
DOCSTATUS_OPS: Final[dict[str, dict[int, str]]] = {
    PURCHASE_ORDER: {1: "po.approve", 2: "po.cancel"},
    PURCHASE_INVOICE: {1: "invoice.approve", 2: "invoice.approve"},
    COMMUNICATION: {1: "communication.insert", 2: "communication.insert"},
}
# A changed guarded field -> operation (any change to the field needs the operation's role).
FIELD_OPS: Final[dict[str, dict[str, str]]] = {
    PURCHASE_ORDER: {"status": "po.update_status"},
    PURCHASE_INVOICE: {
        "on_hold": "invoice.block",
        "release_date": "invoice.block",
        "hold_comment": "invoice.block",
    },
    TODO: {"status": "todo.close"},
    COMMUNICATION: {
        "status": "communication.insert",
        "on_hold": "communication.insert",
        "release_date": "communication.insert",
        "hold_comment": "communication.insert",
    },
}
# A delete -> operation.
TRASH_OPS: Final[dict[str, str]] = {PURCHASE_ORDER: "po.delete", TODO: "todo.close"}
# Values a new document carries by default. A new document with only these is not a change.
DEFAULT_VALUES: Final[tuple[object, ...]] = (None, "", 0, "Draft", "Open")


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

    Calls by anyone but the service user pass. So do operations that are not guarded. An
    unresolved target is refused for the service user whoever the person is.
    """
    if session_user != service_user:
        return Decision(True, NOT_SERVICE_USER)
    if op == UNRESOLVED_OP:
        return Decision(False, UNRESOLVED_TARGET)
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
    """The guarded operation of one request, or None when it is not one of the guarded writes.

    UNRESOLVED_OP when the request names a guarded method whose target cannot be read.
    """
    verb = http_method.upper()
    route = unquote(path)
    for prefix, version in API_PREFIXES:
        if route.startswith(prefix):
            return _api_op(verb, version, route[len(prefix) :], form)
    return None


def ops_for_save(doctype: str, changed: Mapping[str, object], *, is_new: bool) -> frozenset[str]:
    """The operations one save needs.

    `changed` maps each guarded field that changed on the save to its value after the save. For a
    new document it maps each guarded field to the value it will carry; default values count for
    nothing then, so a Purchase User may create a draft.
    """
    ops: set[str] = set()
    for fieldname, value in changed.items():
        if is_new and value in DEFAULT_VALUES:
            continue
        if fieldname == "docstatus":
            op = _docstatus_op(doctype, value)
        else:
            op = FIELD_OPS.get(doctype, {}).get(fieldname)
        if op is not None:
            ops.add(op)
    return frozenset(ops)


def guarded_fields_of(doctype: str) -> tuple[str, ...]:
    """The fields a save of this doctype is checked on (docstatus only where it is submittable)."""
    fields = list(FIELD_OPS.get(doctype, {}))
    if doctype in DOCSTATUS_OPS:
        fields.append("docstatus")
    return tuple(fields)


def submit_ops(doctype: str) -> frozenset[str]:
    return _op_set(DOCSTATUS_OPS.get(doctype, {}).get(1))


def cancel_ops(doctype: str) -> frozenset[str]:
    return _op_set(DOCSTATUS_OPS.get(doctype, {}).get(2))


def trash_ops(doctype: str) -> frozenset[str]:
    return _op_set(TRASH_OPS.get(doctype))


def action_id_is_valid(value: object) -> bool:
    """True for an action id the service issues: act.ct.<tail>, one strict pattern, nothing else."""
    return isinstance(value, str) and ACTION_ID_PATTERN.fullmatch(value) is not None


def is_stamped_doctype(doctype: str) -> bool:
    return doctype in STAMPED_DOCTYPES


def stamp_values(doctype: str, headers: Mapping[str, str | None]) -> dict[str, str]:
    """The guard fields to set on a new document of a stamped doctype, from the request headers.

    A missing or blank header is skipped here. The adapter refuses the insert when one is missing,
    so a stamp is always written with both values.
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


def _op_set(op: str | None) -> frozenset[str]:
    return frozenset({op}) if op is not None else frozenset()


def _docstatus_op(doctype: str, value: object) -> str | None:
    try:
        status = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return UNRESOLVED_OP
    if status == 0:
        return None
    return DOCSTATUS_OPS.get(doctype, {}).get(status, UNRESOLVED_OP)


def _api_op(verb: str, version: str, rest: str, form: Mapping[str, Any]) -> str | None:
    rest = rest.strip("/")
    if rest.startswith("method/"):
        return _rpc_op(version, rest[len("method/") :], form)
    for family in ("resource/", "document/"):
        if rest.startswith(family):
            return _document_op(verb, rest[len(family) :], form)
    return None


def _rpc_op(version: str, tail: str, form: Mapping[str, Any]) -> str | None:
    segments = tail.strip("/").split("/")
    if version == "v2" and len(segments) == 2:
        doctype, method = segments
        module = V2_CONTROLLER_MODULES.get(doctype)
        if module is not None:
            return _dotted_op(f"{module}.{method}", form)
        return UNRESOLVED_OP if method in GUARDED_LEAF_NAMES else None
    if version == "v2" and len(segments) != 1:
        return None
    # api v1 reads only the first segment (frappe splits on "/"). v2 has one segment here.
    return _dotted_op(segments[0], form)


def _document_op(verb: str, tail: str, form: Mapping[str, Any]) -> str | None:
    tail = tail.strip("/")
    match = DOC_METHOD_PATH.fullmatch(tail)
    if match is not None:
        doctype, name, explicit = match["doctype"], match["name"], match["method"]
    else:
        doctype, _, name = tail.partition("/")
        explicit = None
    if verb == "DELETE" and doctype == PURCHASE_ORDER:
        return "po.delete"
    if not name:
        return "po.create" if verb == "POST" and doctype == PURCHASE_ORDER else None
    if doctype == TODO and verb in WRITE_VERBS:
        return "todo.close"
    run_methods = {m for m in (explicit, form.get("run_method")) if isinstance(m, str)}
    ops = {RUN_METHOD_OPS[(doctype, m)] for m in run_methods if (doctype, m) in RUN_METHOD_OPS}
    if len(ops) > 1:
        return UNRESOLVED_OP
    return next(iter(ops), None)


def _dotted_op(dotted: str, form: Mapping[str, Any]) -> str | None:
    if dotted == APPLY_WORKFLOW:
        doctype = _doctype_of(form.get("doc"))
        # An unreadable doc fails closed: it is guarded as a Purchase Order approval.
        if doctype is None or doctype == PURCHASE_ORDER:
            return "po.approve"
        return None
    if dotted in RUN_DOC_METHOD_NAMES:
        return _run_doc_method_op(form)
    if dotted in CLIENT_PO_OPS:
        return _client_op(dotted, form)
    return METHOD_OPS.get(dotted)


def _run_doc_method_op(form: Mapping[str, Any]) -> str | None:
    # frappe uses `dt` when it is truthy, and the `docs` JSON otherwise.
    dt = form.get("dt")
    doctype = (dt if isinstance(dt, str) else None) if dt else _doctype_of(form.get("docs"))
    method = form.get("method")
    if not isinstance(method, str):
        return None
    # A guarded method on a doctype this guard does not know fails closed: the target is unreadable.
    if doctype not in KNOWN_DOCTYPES:
        return UNRESOLVED_OP if method in GUARDED_RUN_METHODS else None
    if doctype == TODO:
        # Any run_doc_method on a ToDo is a status change of a task: guarded.
        return "todo.close"
    return RUN_METHOD_OPS.get((doctype, method))


def _client_op(dotted: str, form: Mapping[str, Any]) -> str | None:
    if dotted == CLIENT_SUBMIT:
        doctype = _doctype_of(form.get("doc"))
        if doctype is None:
            return UNRESOLVED_OP
    else:
        doctype = form.get("doctype")
    return CLIENT_PO_OPS[dotted] if doctype == PURCHASE_ORDER else None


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
    op = operation_of(request.method, request.path, frappe.local.form_dict)
    decision = decide(
        op, session_user, service_user, _request_header(HEADER_ON_BEHALF_OF), _erp_roles_of
    )
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)


def before_insert(doc: Any, method: str | None = None) -> None:
    """Refuse a guarded create by the service user unless both headers are valid, then stamp it.

    The person is the header only: a body field names nobody. The action id must match the issued
    pattern. Both guard fields are then written from the headers, overwriting any value the body
    carried. email.make builds its Communication itself: the headers come from the call that
    before_request has already checked.
    """
    import frappe

    service_user = _service_user()
    session_user = frappe.session.user
    if session_user != service_user:
        return
    person = _request_header(HEADER_ON_BEHALF_OF)
    action = _request_header(HEADER_ACTION_ID)
    decision = decide(
        DOC_INSERT_OPS.get(doc.doctype), session_user, service_user, person, _erp_roles_of
    )
    if not decision.allowed:
        raise frappe.PermissionError(REFUSAL_MESSAGE)
    if is_stamped_doctype(doc.doctype) and not action_id_is_valid(action):
        raise frappe.PermissionError(REFUSAL_MESSAGE)
    for fieldname, value in stamp_values(
        doc.doctype, {HEADER_ON_BEHALF_OF: person, HEADER_ACTION_ID: action}
    ).items():
        doc.set(fieldname, value)


def validate(doc: Any, method: str | None = None) -> None:
    """validate and before_update_after_submit: a save that changes a guarded field needs its role.

    A new document is checked on the values it carries, a saved one on what changed against the
    row in the database. Runs for every route, so a PUT, set_value or savedocs is checked too.
    """
    if not _is_service_session():
        return
    is_new = bool(doc.is_new())
    fields = guarded_fields_of(doc.doctype)
    if is_new:
        changed: dict[str, object] = {f: doc.get(f) for f in fields}
    else:
        doc.get_latest()
        changed = {f: doc.get(f) for f in fields if doc.has_value_changed(f)}
    require_session_ops(ops_for_save(doc.doctype, changed, is_new=is_new))


def before_submit(doc: Any, method: str | None = None) -> None:
    require_session_ops(submit_ops(doc.doctype))


def before_cancel(doc: Any, method: str | None = None) -> None:
    require_session_ops(cancel_ops(doc.doctype))


def on_trash(doc: Any, method: str | None = None) -> None:
    require_session_ops(trash_ops(doc.doctype))


def require_session_ops(ops: Iterable[str]) -> None:
    """Refuse unless the header person may do every operation. Other callers pass.

    With no request there is no header, so the service user's call is refused: fail closed.
    """
    import frappe

    service_user = _service_user()
    session_user = frappe.session.user
    if session_user != service_user:
        return
    person = _request_header(HEADER_ON_BEHALF_OF)
    for op in sorted(ops):
        if not decide(op, session_user, service_user, person, _erp_roles_of).allowed:
            raise frappe.PermissionError(REFUSAL_MESSAGE)


def _is_service_session() -> bool:
    import frappe

    return frappe.session.user == _service_user()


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
