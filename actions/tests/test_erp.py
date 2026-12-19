"""ERPNext HTTP client: auth, typed errors, bodies and encoding (PHASE_5_PLAN A8 and A12)."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ct_actions.erp import ErpClient, GuardHeaderError
from ct_actions.ports import ErpError, ErpRefused, ErpTimeout, ErpTransient

KEY = "ct-key-7731"
SECRET = "ct-secret-9d2f"  # noqa: S105 - test fixture, not a real secret
BASE = "https://erp.test"
PERSON = "ben.buyer"
PERSON_USER = "ben.buyer@ct.localhost"  # the ERPNext User of the person (PHASE_5_PLAN A6)
ACTION = "7f3c9a1e-5b2d-4c1a-9e7f-0a1b2c3d4e5f"
INVOICE_DOC = {
    "data": {"name": "ACC-PINV-1", "modified": "2026-12-01 10:00:00.000000", "docstatus": 1}
}

Handler = Callable[[httpx.Request], httpx.Response]


def client_for(handler: Handler, *, timeout: float = 10.0) -> ErpClient:
    return ErpClient(BASE, KEY, SECRET, transport=httpx.MockTransport(handler), timeout=timeout)


def recorder(status: int = 200, body: Any = None) -> tuple[list[httpx.Request], Handler]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body if body is not None else {"message": "ok"})

    return seen, handler


def assert_no_secret(*texts: str) -> None:
    for text in texts:
        assert KEY not in text
        assert SECRET not in text


# --- auth and secret hygiene -------------------------------------------------------------------


def test_auth_header_is_the_token_pair() -> None:
    seen, handler = recorder(body=INVOICE_DOC)
    client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert seen[0].headers["Authorization"] == f"token {KEY}:{SECRET}"


def test_repr_and_str_never_show_the_secret() -> None:
    client = client_for(recorder()[1])
    assert_no_secret(repr(client), str(client))


def test_empty_credentials_are_refused_without_echo() -> None:
    with pytest.raises(ValueError, match="credentials") as info:
        ErpClient(BASE, "", SECRET)
    assert SECRET not in str(info.value)


def test_secrets_come_from_arguments_not_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERPNEXT_API_SECRET", "from-env-should-not-win")
    seen, handler = recorder(body=INVOICE_DOC)
    client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert seen[0].headers["Authorization"] == f"token {KEY}:{SECRET}"


def test_base_url_trailing_slash_is_not_doubled() -> None:
    seen, handler = recorder(body=INVOICE_DOC)
    ErpClient(BASE + "/", KEY, SECRET, transport=httpx.MockTransport(handler)).get_doc(
        "Purchase Invoice", "ACC-PINV-1"
    )
    assert seen[0].url.raw_path.decode() == "/api/resource/Purchase%20Invoice/ACC-PINV-1"


# --- reads -------------------------------------------------------------------------------------


def test_get_doc_reads_the_resource_and_its_modified_stamp() -> None:
    seen, handler = recorder(body=INVOICE_DOC)
    doc = client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert seen[0].method == "GET"
    assert seen[0].url.raw_path.decode() == "/api/resource/Purchase%20Invoice/ACC-PINV-1"
    assert doc.doctype == "Purchase Invoice"
    assert doc.name == "ACC-PINV-1"
    assert doc.modified == "2026-12-01 10:00:00.000000"
    assert doc.data["docstatus"] == 1


def test_names_with_slashes_are_percent_encoded() -> None:
    seen, handler = recorder(body={"data": {"name": "X", "modified": "t"}})
    client_for(handler).get_doc("Purchase Invoice", "ACC-PINV/2026/001")
    assert seen[0].url.raw_path.decode() == "/api/resource/Purchase%20Invoice/ACC-PINV%2F2026%2F001"


def test_a_non_json_read_is_a_bad_response_not_an_echo() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"<html>{KEY} {SECRET}</html>")

    with pytest.raises(ErpError) as info:
        client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert info.value.code == "bad_response"
    assert info.value.status == 200
    assert_no_secret(str(info.value), repr(info.value))


def test_find_by_action_id_sends_the_encoded_filter() -> None:
    seen, handler = recorder(body={"data": []})
    client_for(handler).find_by_action_id("Purchase Order", ACTION)
    request = seen[0]
    assert request.method == "GET"
    assert request.url.raw_path.decode().startswith("/api/resource/Purchase%20Order?")
    assert json.loads(request.url.params["filters"]) == [["ct_action_id", "=", ACTION]]
    assert json.loads(request.url.params["fields"]) == ["name", "modified"]
    assert request.url.params["limit_page_length"] == "1"


def test_find_by_action_id_returns_the_match_or_none() -> None:
    _, found = recorder(body={"data": [{"name": "PUR-ORD-1", "modified": "2026-12-01 10:00:00"}]})
    doc = client_for(found).find_by_action_id("Purchase Order", ACTION)
    assert doc is not None
    assert doc.name == "PUR-ORD-1"
    assert doc.modified == "2026-12-01 10:00:00"

    _, empty = recorder(body={"data": []})
    assert client_for(empty).find_by_action_id("Purchase Order", ACTION) is None


def test_find_by_action_id_escapes_hostile_values() -> None:
    hostile = "a&limit_page_length=99\"'%"
    seen, handler = recorder(body={"data": []})
    client_for(handler).find_by_action_id("Purchase Order", hostile)
    params = seen[0].url.params
    assert json.loads(params["filters"]) == [["ct_action_id", "=", hostile]]
    assert params["limit_page_length"] == "1"


# --- a Communication lookup goes through the ct_hooks read method (lead decision A) -------------

FIND_COMMUNICATION = "/api/method/ct_hooks.api.find_communication"


def test_a_communication_lookup_posts_the_action_id_to_the_read_method() -> None:
    seen, handler = recorder(
        body={"message": {"name": "COMM-0001", "modified": "2026-12-01 10:00:00.000000"}}
    )
    doc = client_for(handler).find_by_action_id("Communication", ACTION)
    assert len(seen) == 1, "one call, no REST list"
    request = seen[0]
    assert request.method == "POST"
    assert request.url.raw_path.decode() == FIND_COMMUNICATION
    assert json.loads(request.content) == {"action_id": ACTION}
    assert doc is not None
    assert doc.doctype == "Communication"
    assert doc.name == "COMM-0001"
    assert doc.modified == "2026-12-01 10:00:00.000000"


def test_a_communication_lookup_sends_no_guard_headers_it_is_a_read() -> None:
    seen, handler = recorder(body={"message": None})
    client_for(handler).find_by_action_id("Communication", ACTION)
    assert "x-ct-on-behalf-of" not in seen[0].headers
    assert "x-ct-action-id" not in seen[0].headers


def test_a_communication_lookup_with_nothing_stored_is_none() -> None:
    _, null = recorder(body={"message": None})
    assert client_for(null).find_by_action_id("Communication", ACTION) is None
    _, absent = recorder(body={})
    assert client_for(absent).find_by_action_id("Communication", ACTION) is None


def test_a_hostile_action_id_for_a_communication_is_sent_only_as_a_json_value() -> None:
    hostile = "a&limit_page_length=99\"'%"
    seen, handler = recorder(body={"message": None})
    client_for(handler).find_by_action_id("Communication", hostile)
    request = seen[0]
    assert request.url.query == b""
    assert json.loads(request.content) == {"action_id": hostile}


@pytest.mark.parametrize(
    "message",
    ["COMM-0001", {"name": "COMM-0001"}, {"name": 7, "modified": "x"}, {"modified": "x"}],
)
def test_a_malformed_communication_answer_is_a_bad_response(message: Any) -> None:
    _, handler = recorder(body={"message": message})
    with pytest.raises(ErpError) as info:
        client_for(handler).find_by_action_id("Communication", ACTION)
    assert info.value.code == "bad_response"


@pytest.mark.parametrize("doctype", ["Purchase Invoice", "Supplier", "Comment"])
def test_find_by_action_id_is_limited_to_po_and_communication(doctype: str) -> None:
    seen, handler = recorder(body={"data": []})
    with pytest.raises(ValueError, match="not allowed"):
        client_for(handler).find_by_action_id(doctype, ACTION)
    assert seen == []


# --- writes: bodies and guard fields -----------------------------------------------------------


def test_run_doc_method_body_has_the_method_and_args_but_no_guard_fields() -> None:
    seen, handler = recorder()
    client_for(handler).run_doc_method(
        "Purchase Invoice",
        "ACC-PINV-1",
        "block_invoice",
        {"hold_comment": "dup check"},
        on_behalf_of=PERSON,
        action_id=ACTION,
    )
    request = seen[0]
    assert request.method == "POST"
    assert request.url.raw_path.decode() == "/api/resource/Purchase%20Invoice/ACC-PINV-1"
    # frappe passes every form key to run_method as a kwarg, so guard fields never go in the body.
    assert json.loads(request.content) == {
        "run_method": "block_invoice",
        "hold_comment": "dup check",
    }
    assert request.headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert request.headers["X-CT-Action-Id"] == ACTION


def test_call_method_posts_args_with_guard_headers_and_no_guard_body_fields() -> None:
    seen, handler = recorder()
    client_for(handler).call_method(
        "erpnext.buying.doctype.purchase_order.purchase_order.update_status",
        {"status": "On Hold", "name": "PUR-ORD-1"},
        on_behalf_of=PERSON,
        action_id=ACTION,
    )
    request = seen[0]
    assert request.method == "POST"
    assert request.url.raw_path.decode() == (
        "/api/method/erpnext.buying.doctype.purchase_order.purchase_order.update_status"
    )
    assert json.loads(request.content) == {"status": "On Hold", "name": "PUR-ORD-1"}
    assert request.headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert request.headers["X-CT-Action-Id"] == ACTION


@pytest.mark.parametrize(
    "send",
    [
        lambda c: c.run_doc_method(
            "Purchase Invoice", "A", "block_invoice", {}, on_behalf_of=PERSON, action_id=ACTION
        ),
        lambda c: c.call_method("frappe.a.b", {}, on_behalf_of=PERSON, action_id=ACTION),
        lambda c: c.create_doc("Purchase Order", {}, on_behalf_of=PERSON, action_id=ACTION),
        lambda c: c.delete_doc("Purchase Order", "A", on_behalf_of=PERSON, action_id=ACTION),
    ],
)
def test_every_write_with_an_action_id_sends_both_guard_headers(
    send: Callable[[ErpClient], object],
) -> None:
    seen, handler = recorder(body={"data": {"name": "A", "modified": "t"}})
    send(client_for(handler))
    assert len(seen) == 1
    assert seen[0].headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert seen[0].headers["X-CT-Action-Id"] == ACTION


@pytest.mark.parametrize("bad", ["ben\nX-Evil: 1", "ben\rx", "ben\x00", "ben\x7f", "bén", "ben\tx"])
def test_a_person_with_control_or_non_ascii_characters_is_refused_before_sending(bad: str) -> None:
    seen, handler = recorder()
    with pytest.raises(GuardHeaderError):
        client_for(handler).run_doc_method(
            "Purchase Invoice", "A", "block_invoice", {}, on_behalf_of=bad, action_id=ACTION
        )
    assert seen == []


@pytest.mark.parametrize("bad", ["7f3c\n9a1e", "7f3c\x00", "7f3c\r\nX: y", "7f3c é"])
def test_an_action_id_with_control_or_non_ascii_characters_is_refused_before_sending(
    bad: str,
) -> None:
    seen, handler = recorder()
    with pytest.raises(GuardHeaderError):
        client_for(handler).call_method("frappe.a.b", {}, on_behalf_of=PERSON, action_id=bad)
    assert seen == []


def test_header_values_are_sent_trimmed_and_the_error_is_a_value_error() -> None:
    seen, handler = recorder()
    client_for(handler).call_method("frappe.a.b", {}, on_behalf_of=f" {PERSON} ", action_id=ACTION)
    assert seen[0].headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert issubclass(GuardHeaderError, ValueError)


def test_a_person_code_is_sent_as_the_erpnext_user_name() -> None:
    """PHASE_5_PLAN A6: each person is the ERPNext User <user_code>@ct.localhost, and the guard
    checks the header against that User name. A name that already has an @ is sent unchanged."""
    seen, handler = recorder()
    client_for(handler).call_method("frappe.a.b", {}, on_behalf_of="ana.clerk", action_id=ACTION)
    client_for(handler).call_method(
        "frappe.a.b", {}, on_behalf_of="mia.manager@ct.localhost", action_id=ACTION
    )
    assert [s.headers["X-CT-On-Behalf-Of"] for s in seen] == [
        "ana.clerk@ct.localhost",
        "mia.manager@ct.localhost",
    ]


@pytest.mark.parametrize("dotted", ["", "a/b", "frappe;drop", "frappe..x", "1abc.def", "os system"])
def test_call_method_refuses_names_that_are_not_dotted_identifiers(dotted: str) -> None:
    seen, handler = recorder()
    with pytest.raises(ValueError, match="method name"):
        client_for(handler).call_method(dotted, {}, on_behalf_of=PERSON, action_id=ACTION)
    assert seen == []


def test_create_doc_posts_the_doctype_values_and_guard_fields() -> None:
    seen, handler = recorder(
        body={"data": {"name": "PUR-ORD-1", "modified": "2026-12-19 09:00:00"}}
    )
    items = [{"item_code": "BOLT", "qty": 10}]
    doc = client_for(handler).create_doc(
        "Purchase Order",
        {"supplier": "ACME", "items": items},
        on_behalf_of=PERSON,
        action_id=ACTION,
    )
    request = seen[0]
    assert request.method == "POST"
    assert request.url.raw_path.decode() == "/api/resource/Purchase%20Order"
    # A create also carries the two fields in the body (real doc fields on PO and Communication).
    assert json.loads(request.content) == {
        "doctype": "Purchase Order",
        "supplier": "ACME",
        "items": items,
        "ct_on_behalf_of": PERSON_USER,
        "ct_action_id": ACTION,
    }
    assert request.headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert request.headers["X-CT-Action-Id"] == ACTION
    assert doc.name == "PUR-ORD-1"
    assert doc.modified == "2026-12-19 09:00:00"


def test_guard_fields_cannot_be_smuggled_through_args_or_values() -> None:
    seen, handler = recorder()
    client = client_for(handler)
    bad_args = [
        {"run_method": "x"},
        {"ct_on_behalf_of": "someone.else"},
        {"ct_action_id": "other"},
    ]
    for bad in bad_args:
        with pytest.raises(ValueError, match="reserved"):
            client.run_doc_method(
                "Purchase Invoice", "A", "block_invoice", bad, on_behalf_of=PERSON, action_id=ACTION
            )
        with pytest.raises(ValueError, match="reserved"):
            client.call_method("frappe.a.b", bad, on_behalf_of=PERSON, action_id=ACTION)
        with pytest.raises(ValueError, match="reserved"):
            client.create_doc("Purchase Order", bad, on_behalf_of=PERSON, action_id=ACTION)
    with pytest.raises(ValueError, match="reserved"):
        client.create_doc(
            "Purchase Order", {"doctype": "Supplier"}, on_behalf_of=PERSON, action_id=ACTION
        )
    assert seen == []


def test_delete_doc_sends_guard_headers_and_no_query_or_body() -> None:
    seen, handler = recorder(status=202)
    client_for(handler).delete_doc(
        "Purchase Order", "PUR-ORD-1", on_behalf_of=PERSON, action_id=ACTION
    )
    request = seen[0]
    assert request.method == "DELETE"
    assert request.url.raw_path.decode() == "/api/resource/Purchase%20Order/PUR-ORD-1"
    assert request.headers["X-CT-On-Behalf-Of"] == PERSON_USER
    assert request.headers["X-CT-Action-Id"] == ACTION
    assert request.content == b""


def test_add_comment_uses_frappes_comment_method_not_a_rest_insert() -> None:
    """A REST insert of Comment is refused for an API user without doctype access (ERPNext answers
    403 "does not have doctype access via role permission for document Comment"). frappe's own
    add_comment checks the caller can read the document and inserts the comment itself."""
    seen, handler = recorder()
    client_for(handler).add_comment(
        "Purchase Invoice", "ACC-PINV-1", "held for duplicate check", on_behalf_of=PERSON
    )
    assert seen[0].url.raw_path.decode() == "/api/method/frappe.desk.form.utils.add_comment"
    body = json.loads(seen[0].content)
    assert body["reference_doctype"] == "Purchase Invoice"
    assert body["reference_name"] == "ACC-PINV-1"
    assert body["content"] == "held for duplicate check"
    assert body["comment_email"] == PERSON_USER
    assert seen[0].headers["X-CT-On-Behalf-Of"] == PERSON_USER


def test_every_write_refuses_a_missing_person_before_sending() -> None:
    seen, handler = recorder()
    client = client_for(handler)
    writes: list[Callable[[], object]] = [
        lambda: client.run_doc_method(
            "Purchase Invoice", "A", "block_invoice", {}, on_behalf_of="", action_id=ACTION
        ),
        lambda: client.call_method("frappe.a.b", {}, on_behalf_of="", action_id=ACTION),
        lambda: client.create_doc("Purchase Order", {}, on_behalf_of="", action_id=ACTION),
        lambda: client.delete_doc("Purchase Order", "A", on_behalf_of="", action_id=ACTION),
        lambda: client.add_comment("Purchase Invoice", "A", "x", on_behalf_of=""),
    ]
    for write in writes:
        with pytest.raises(ValueError, match="person"):
            write()
    assert seen == []


# --- status mapping and failure hygiene --------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "error_type", "code"),
    [
        (302, ErpRefused, "http_302"),
        (400, ErpRefused, "http_400"),
        (403, ErpRefused, "http_403"),
        (404, ErpRefused, "http_404"),
        (417, ErpRefused, "http_417"),
        (429, ErpTransient, "http_429"),
        (500, ErpTransient, "http_500"),
        (503, ErpTransient, "http_503"),
    ],
)
def test_status_maps_to_a_typed_error_with_a_fixed_code(
    status: int, error_type: type[ErpError], code: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=f"server said {KEY}:{SECRET} for {request.url}")

    with pytest.raises(error_type) as info:
        client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert info.value.code == code
    assert info.value.status == status
    assert info.value.__context__ is None
    assert_no_secret(str(info.value), repr(info.value), code)


@pytest.mark.parametrize("status", [200, 201, 202, 204])
def test_two_hundreds_are_success(status: int) -> None:
    _, handler = recorder(status=status)
    client_for(handler).delete_doc(
        "Purchase Order", "PUR-ORD-1", on_behalf_of=PERSON, action_id=ACTION
    )


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout,
        httpx.ConnectTimeout,
        httpx.WriteTimeout,
        httpx.ConnectError,
        httpx.ReadError,
    ],
)
def test_transport_failures_are_unknown_outcomes_with_no_detail(
    error: type[httpx.TransportError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error(f"reset by peer {SECRET}", request=request)

    with pytest.raises(ErpTimeout) as info:
        client_for(handler).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert info.value.code == "timeout"
    assert info.value.status is None
    assert info.value.__context__ is None
    assert info.value.__cause__ is None
    assert_no_secret(str(info.value), repr(info.value))


def test_timeout_is_applied_to_every_request() -> None:
    seen, handler = recorder(body=INVOICE_DOC)
    client_for(handler, timeout=3.5).get_doc("Purchase Invoice", "ACC-PINV-1")
    assert seen[0].extensions["timeout"]["read"] == 3.5


def test_call_method_sends_a_doctype_argument_the_method_takes() -> None:
    """email.make takes `doctype` and `name` as its own arguments. Only a REST resource body
    reserves `doctype` (it names the resource), so a method call must send it."""
    seen, handler = recorder()
    client_for(handler).call_method(
        "frappe.core.doctype.communication.email.make",
        {"doctype": "Purchase Order", "name": "PUR-ORD-1", "recipients": ["a@example.com"]},
        on_behalf_of=PERSON,
        action_id=ACTION,
    )
    body = json.loads(seen[0].content)
    assert body == {
        "doctype": "Purchase Order",
        "name": "PUR-ORD-1",
        "recipients": ["a@example.com"],
    }
    assert seen[0].headers["X-CT-On-Behalf-Of"] == PERSON_USER
