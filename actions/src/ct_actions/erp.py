"""ERPNext REST client: the only HTTP code in ct_actions (PHASE_5_PLAN A8, A12).

Implements `ports.ErpPort` over httpx. The secrets arrive as arguments and live only in the
Authorization header value: no error, repr, or log carries them. Every failure raises a typed
`ErpError` with a FIXED code and the HTTP status, never a response body, header or request value.
The class never reads the environment; the service does.
"""

import json
import re
from collections.abc import Mapping
from types import TracebackType
from typing import Any, Final
from urllib.parse import quote

import httpx

from ct_actions.ports import ErpDoc, ErpError, ErpRefused, ErpTimeout, ErpTransient

# Doctypes whose ct_action_id is unique and may be looked up before a retry (PHASE_5_PLAN A7).
LOOKUP_DOCTYPES: Final = frozenset({"Purchase Order", "Communication"})
# Fields the client owns; callers may not pass them, so the guard identity cannot be spoofed.
RESERVED_KEYS: Final = frozenset({"doctype", "run_method", "ct_on_behalf_of", "ct_action_id"})
# A method call (/api/method/...) keeps its own `doctype` argument: only guard fields are kept out.
METHOD_RESERVED_KEYS: Final = frozenset({"run_method", "ct_on_behalf_of", "ct_action_id"})
# The guard identity travels in headers on every write. frappe passes every form key to
# run_method as a kwarg, so a body key would reach block_invoice(**kwargs) and raise TypeError.
HEADER_ON_BEHALF_OF: Final = "X-CT-On-Behalf-Of"
HEADER_ACTION_ID: Final = "X-CT-Action-Id"
# The domain of the ERPNext users of the persons (PHASE_5_PLAN A6; actions_setup.EMAIL_DOMAIN).
ERP_USER_DOMAIN: Final = "ct.localhost"
ADD_COMMENT_PATH: Final = "/api/method/frappe.desk.form.utils.add_comment"
# The read-only lookup of a stored Communication (ct_hooks/api.py). frappe's REST list hides Email
# Communications from the service user, so a lost email is confirmed through this method instead.
FIND_COMMUNICATION_PATH: Final = "/api/method/ct_hooks.api.find_communication"
COMMUNICATION: Final = "Communication"
DEFAULT_TIMEOUT_S: Final = 10.0
_DOTTED_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
# Header values: printable ASCII only, so no control character or line break can split a header.
_HEADER_TEXT: Final = re.compile(r"[ -~]+")


class GuardHeaderError(ValueError):
    """The person or action id cannot be sent in a header (a control character or non-ASCII)."""


class ErpClient:
    """Calls ERPNext v16 as the narrowly scoped service user (A6). Use as a context manager."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        api_secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if not api_key or not api_secret:
            raise ValueError("ERPNext credentials are required")
        if not base_url:
            raise ValueError("ERPNext base URL is required")
        self._base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self._base_url,
            headers={
                "Authorization": f"token {api_key}:{api_secret}",
                "Accept": "application/json",
            },
            transport=transport,
            timeout=timeout,
        )

    def __repr__(self) -> str:
        return f"ErpClient(base_url={self._base_url!r})"

    def __enter__(self) -> "ErpClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # --- reads ----------------------------------------------------------------------------------

    def get_doc(self, doctype: str, name: str) -> ErpDoc:
        response = self._send("GET", _resource_path(doctype, name))
        data = _resource_data(_json_object(response), response.status_code)
        return ErpDoc(doctype=doctype, name=name, modified=str(data["modified"]), data=data)

    def find_by_action_id(self, doctype: str, action_id: str) -> ErpDoc | None:
        if doctype not in LOOKUP_DOCTYPES:
            raise ValueError("lookup doctype is not allowed")
        if not action_id:
            raise ValueError("action id is required for a lookup")
        if doctype == COMMUNICATION:
            return self._find_communication(action_id)
        params = {
            "filters": json.dumps([["ct_action_id", "=", action_id]]),
            "fields": json.dumps(["name", "modified"]),
            "limit_page_length": "1",
        }
        response = self._send("GET", _collection_path(doctype), params=params)
        rows = _json_object(response).get("data")
        if not isinstance(rows, list):
            raise ErpError("bad_response", response.status_code)
        if not rows:
            return None
        row = rows[0]
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ErpError("bad_response", response.status_code)
        if not isinstance(row.get("modified"), str):
            raise ErpError("bad_response", response.status_code)
        return ErpDoc(doctype=doctype, name=row["name"], modified=row["modified"])

    def find_open_todo(
        self, reference_doctype: str, reference_name: str, allocated_to: str
    ) -> bool:
        params = {
            "filters": json.dumps(
                [
                    ["reference_type", "=", reference_doctype],
                    ["reference_name", "=", reference_name],
                    ["allocated_to", "=", allocated_to],
                    ["status", "=", "Open"],
                ]
            ),
            "fields": json.dumps(["name"]),
            "limit_page_length": "1",
        }
        response = self._send("GET", _collection_path("ToDo"), params=params)
        rows = _json_object(response).get("data")
        if not isinstance(rows, list):
            raise ErpError("bad_response", response.status_code)
        return bool(rows)

    def _find_communication(self, action_id: str) -> ErpDoc | None:
        # A read: no guard headers. The method answers with the stored name and stamp, or null.
        response = self._send("POST", FIND_COMMUNICATION_PATH, body={"action_id": action_id})
        message = _json_object(response).get("message")
        if message is None:
            return None
        if not isinstance(message, dict):
            raise ErpError("bad_response", response.status_code)
        if not isinstance(message.get("name"), str) or not isinstance(message.get("modified"), str):
            raise ErpError("bad_response", response.status_code)
        return ErpDoc(doctype=COMMUNICATION, name=message["name"], modified=message["modified"])

    # --- writes ---------------------------------------------------------------------------------

    def run_doc_method(
        self,
        doctype: str,
        name: str,
        method: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]:
        headers = _guard_headers(on_behalf_of, action_id)
        body = _plain_body({"run_method": method}, args)
        return _json_object(
            self._send("POST", _resource_path(doctype, name), body=body, headers=headers)
        )

    def call_method(
        self,
        dotted: str,
        args: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> Mapping[str, Any]:
        if not _DOTTED_NAME.fullmatch(dotted):
            raise ValueError("invalid method name")
        headers = _guard_headers(on_behalf_of, action_id)
        # A method takes its own arguments: email.make takes `doctype` and `name`. Only the guard
        # fields and run_method (a REST field) are kept out of a method call's values.
        body = _plain_body({}, args, METHOD_RESERVED_KEYS)
        return _json_object(self._send("POST", f"/api/method/{dotted}", body=body, headers=headers))

    def create_doc(
        self,
        doctype: str,
        values: Mapping[str, Any],
        *,
        on_behalf_of: str,
        action_id: str,
    ) -> ErpDoc:
        headers = _guard_headers(on_behalf_of, action_id)
        # On a create the two guard values are real doc fields (PO and Communication), so the body
        # carries them too; ct_hooks stamps from the headers when they are missing.
        body = {
            **_plain_body({"doctype": doctype}, values),
            "ct_on_behalf_of": headers[HEADER_ON_BEHALF_OF],
            "ct_action_id": headers[HEADER_ACTION_ID],
        }
        response = self._send("POST", _collection_path(doctype), body=body, headers=headers)
        data = _resource_data(_json_object(response), response.status_code)
        return ErpDoc(
            doctype=doctype, name=str(data["name"]), modified=str(data["modified"]), data=data
        )

    def delete_doc(self, doctype: str, name: str, *, on_behalf_of: str, action_id: str) -> None:
        headers = _guard_headers(on_behalf_of, action_id)
        self._send("DELETE", _resource_path(doctype, name), headers=headers)

    def add_comment(self, doctype: str, name: str, text: str, *, on_behalf_of: str) -> None:
        headers = _person_header(on_behalf_of)
        # frappe's own add_comment, not a REST insert of Comment: an API user without doctype access
        # to Comment is refused (403). The method checks the caller can read the document and
        # inserts the comment; the person is named in the text the action writes.
        person = erp_user_of(on_behalf_of)
        body: dict[str, Any] = {
            "reference_doctype": doctype,
            "reference_name": name,
            "content": text,
            "comment_email": person,
            "comment_by": person,
        }
        self._send("POST", ADD_COMMENT_PATH, body=body, headers=headers)

    # --- transport ------------------------------------------------------------------------------

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response: httpx.Response | None = self._http.request(
                method, path, params=params, json=body, headers=headers
            )
        except httpx.TransportError:
            response = None
        # Raised outside the except block so no transport detail is chained onto the error.
        if response is None:
            raise ErpTimeout("timeout")
        _check_status(response)
        return response


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if 200 <= status <= 299:
        return
    if status == 429 or status >= 500:
        raise ErpTransient(f"http_{status}", status)
    raise ErpRefused(f"http_{status}", status)


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed: object = response.json()
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        raise ErpError("bad_response", response.status_code)
    return parsed


def _resource_data(body: Mapping[str, Any], status: int) -> dict[str, Any]:
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise ErpError("bad_response", status)
    if not isinstance(data.get("modified"), str):
        raise ErpError("bad_response", status)
    return data


def _collection_path(doctype: str) -> str:
    return f"/api/resource/{quote(doctype, safe='')}"


def _resource_path(doctype: str, name: str) -> str:
    return f"{_collection_path(doctype)}/{quote(name, safe='')}"


def _plain_body(
    head: Mapping[str, Any], values: Mapping[str, Any], reserved: frozenset[str] = RESERVED_KEYS
) -> dict[str, Any]:
    if reserved.intersection(values):
        raise ValueError("reserved guard field in request values")
    return {**head, **values}


def _guard_headers(on_behalf_of: str, action_id: str) -> dict[str, str]:
    person = _person_header(on_behalf_of)
    _require_action(action_id)
    return {**person, HEADER_ACTION_ID: _header_text(action_id, "action id")}


def _person_header(on_behalf_of: str) -> dict[str, str]:
    _require_person(on_behalf_of)
    return {HEADER_ON_BEHALF_OF: _header_text(erp_user_of(on_behalf_of), "person")}


def erp_user_of(person: str) -> str:
    """The ERPNext User name of an authority person: `<user_code>@ct.localhost` (PHASE_5_PLAN A6,
    as actions_setup creates it). The guard checks the header against that User, so the bare code
    is never sent. A name that already carries an @ is taken as the User name."""
    name = person.strip()
    return name if "@" in name else f"{name}@{ERP_USER_DOMAIN}"


def _header_text(value: str, label: str) -> str:
    text = value.strip()
    if _HEADER_TEXT.fullmatch(text) is None:
        # The message names the field only, never the value.
        raise GuardHeaderError(f"the {label} is not plain printable ASCII")
    return text


def _require_person(on_behalf_of: str) -> None:
    if not on_behalf_of.strip():
        raise ValueError("a person is required for every write")


def _require_action(action_id: str) -> None:
    if not action_id.strip():
        raise ValueError("an action id is required for every write")
