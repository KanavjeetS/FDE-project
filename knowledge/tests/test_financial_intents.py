"""Development regressions for the actual ask -> route -> fixed catalog -> answer path.

Local synthetic data only. SQLite translates parameter markers and ::text; it
is NOT evidence for PostgreSQL RLS, production concurrency, or model accuracy.
"""

import json
import re
import sqlite3
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import kl_mcp_support as support
import pytest

from ct_knowledge import metrics
from ct_knowledge.answer import MetricEvidence, metric_value
from ct_knowledge.audit import MemoryAuditSink
from ct_knowledge.auth import Scope, load_users
from ct_knowledge.mcp_server import KnowledgeService, build_app

VISIBLE = Scope("synthetic", frozenset({"role:buyer"}))
HIDDEN = Scope("outside", frozenset({"user:outside"}))


class CatalogBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[Scope, str]] = []
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            ATTACH ':memory:' AS kl;
            CREATE TABLE kl.s(id TEXT, vendor_code TEXT);
            CREATE TABLE kl.i(supplier_id TEXT, amount_eur REAL, outstanding_eur REAL,
                              on_hold INTEGER, status TEXT);
            CREATE TABLE kl.p(supplier_id TEXT, grand_total_eur REAL, status TEXT);
            CREATE VIEW kl.v_supplier AS SELECT * FROM s WHERE visible()=1;
            CREATE VIEW kl.v_invoice AS SELECT * FROM i WHERE visible()=1;
            CREATE VIEW kl.v_purchase_order AS SELECT * FROM p WHERE visible()=1;
            CREATE VIEW kl.v_metric_invoices_by_status AS
              SELECT status, count(*) invoice_count, sum(amount_eur) total_amount_eur
              FROM v_invoice GROUP BY status;
            CREATE VIEW kl.v_metric_invoices_on_hold AS
              SELECT supplier_id, count(*) invoice_count, sum(amount_eur) total_amount_eur,
                     sum(outstanding_eur) total_outstanding_eur FROM v_invoice
               WHERE on_hold GROUP BY supplier_id;
            INSERT INTO kl.s VALUES ('sup.test.A','vendorID_0001'),('sup.test.B','vendorID_0002');
            INSERT INTO kl.i VALUES
              ('sup.test.A',45,5,1,'SUBMITTED'),('sup.test.A',95,35,1,'SUBMITTED'),
              ('sup.test.A',18,0,0,'PAID'),('sup.test.B',90,70,0,'DRAFT'),
              ('sup.test.B',22,22,0,'CANCELLED');
            INSERT INTO kl.p VALUES
              ('sup.test.A',45,'DRAFT'),('sup.test.A',55,'APPROVED'),('sup.test.B',99,'CLOSED');
        """)

    def metric(self, scope: Scope, name: str, params: Mapping[str, Any]) -> MetricEvidence:
        self.calls.append((scope, name))
        self.db.create_function("visible", 0, lambda: int("role:buyer" in scope.principals))
        sql, values = metrics.build(name, params)
        sql = re.sub(r"%\((\w+)\)s", r":\1", sql.replace("::text", ""))
        rows = tuple(dict(row) for row in self.db.execute(sql, values))
        view = {
            "invoice_summary": "kl.v_invoice",
            "open_po_summary": "kl.v_purchase_order",
        }.get(name, f"kl.v_metric_{name}")
        return MetricEvidence(
            name, view, rows, "total_amount_eur" if name == "invoices_on_hold" else None
        )


@pytest.fixture
def service():
    backend = CatalogBackend()
    try:
        yield KnowledgeService(backend), backend
    finally:
        backend.db.close()


@pytest.mark.parametrize(
    ("question", "expected", "unit"),
    [
        ("How many invoices are on hold?", "2", "records"),
        ("What is the average amount of held invoices?", "70.00", "EUR"),
        ("How many invoices are not on hold?", "3", "records"),
        ("Average invoice amount not on hold for vendorID_0002", "56.00", "EUR"),
        ("What is the total value of invoices off hold for vendorID_0001?", "18.00", "EUR"),
        ("Count paid invoices", "1", "records"),
        ("Total value of cancelled invoices", "22.00", "EUR"),
        ("How many open invoices?", "3", "records"),
        ("Average open invoice value in euros", "36.67", "EUR"),
        ("Average amount of all invoices", "54.00", "EUR"),
        ("Total number of open purchase orders", "2", "records"),
        ("Average open PO value in EUR for vendorID_0001", "50.00", "EUR"),
        ("Number of held invoices for sup.test.B", "0", "records"),
        ("How many open invoices does vendorID_0001 have?", "2", "records"),
        ("How many invoices does supplier sup.test.A have on hold?", "2", "records"),
        ("How many invoices does vendorID_0002 currently have?", "2", "records"),
        ("How many invoices not on hold does the vendor sup.test.A have?", "1", "records"),
        ("How many open invoices has vendorID_0002?", "1", "records"),
        ("How many open purchase orders does vendorID_0002 have?", "0", "records"),
    ],
)
def test_scoped_catalog_scalar(service, question, expected, unit):
    svc, backend = service
    answer = svc.ask(VISIBLE, question)
    assert answer.route == "sql" and answer.value == Decimal(expected)
    assert answer.to_dict()["value"] == expected
    assert answer.citations[0]["unit"] == unit
    assert answer.citations[0]["view"] in {"kl.v_invoice", "kl.v_purchase_order"}
    assert unit in answer.text and backend.calls[0][0] == VISIBLE
    if unit == "records":
        assert "EUR" not in answer.text


def test_missing_average_not_zero_and_scope_not_widened(service):
    svc, backend = service
    answer = svc.ask(HIDDEN, "Average amount of open invoices")
    assert answer.route == "sql" and answer.value is None and "no measured values" in answer.text
    assert backend.calls == [(HIDDEN, "invoice_summary")]


def test_breakdown_not_aggregate_total(service):
    svc, _ = service
    for q, expected in [
        ("How many invoices by status?", "SUBMITTED: 2 records"),
        ("Total invoice value by status", "SUBMITTED: 140.0 EUR"),
    ]:
        answer = svc.ask(VISIBLE, q)
        assert expected in answer.text and answer.value is None


@pytest.mark.parametrize(
    "question",
    [
        "Total value of open invoices in USD",
        "What is the total open invoice value in CAD?",
        "What is the average invoice amount in JPY?",
        "How many held invoices in GBP?",
        "Total value of invoices on hold for an unknown vendor",
        "Count invoices for vendorID_0001 and vendorID_0002",
        "Number of invoices for",
        "Count disputed invoices",
        "Count open invoices on hold",
        "Count invoices not not held",
        "How many invoices were on hold last month?",
        "Paid invoices above €10",
        "Average invoice value per supplier",
        "Total invoice value excluding vendorID_0001",
        "Median value of held invoices",
        "What is the total number and value of held invoices?",
        "What is the status of an invoice?",
        "What is the total open invoice value in EUR or USD?",
        "Compare held invoices to last Friday",
        "Release invoices on hold for vendorID_0001",
        "How many held invoices with amount greater than 10 EUR?",
        "What is the total open invoices?",
        "How many invoices that are not paid?",
        "Count invoices of supplier A",
        "How many invoices does supplier unknown have?",
        "How many invoices does vendorID_0001 have in CAD?",
        "How many open invoices does vendorID_0001 have excluding vendorID_0002?",
        "How many open invoices does vendorID_0001 have including paid ones?",
        "How many held invoices does vendorID_0001 have above EUR 10?",
        "How many held invoices does vendorID_0001 have last year?",
        "How many open invoices does vendorID_0001 have on hold?",
        "How many invoices have been on hold for vendorID_0001?",
        "How many invoices does vendorID_0001 have and vendorID_0002?",
        "How many invoices has vendorID_0001 in GBP?",
        "How many invoices has vendorID_0001 had?",
        "How many not paid invoices does vendorID_0001 have?",
    ],
)
def test_unsupported_conditions_do_not_touch_any_backend(service, question):
    svc, backend = service
    answer = svc.ask(VISIBLE, question)
    assert answer.route == "clarify" and answer.value is None
    assert answer.citations == () and "specify" in answer.text
    assert backend.calls == []


def test_truncated_legacy_breakdown_reruns_uncapped_scalar(service):
    svc, backend = service
    for n in range(50):
        key = f"sup.test.extra{n}"
        backend.db.execute("INSERT INTO kl.s VALUES (?,?)", (key, f"vendorID_{100 + n}"))
        backend.db.execute("INSERT INTO kl.i VALUES (?,1,1,1,'DRAFT')", (key,))
    answer = svc.ask(VISIBLE, "Total value of all invoices on hold")
    assert answer.value == Decimal("190.00")
    assert [name for _, name in backend.calls] == ["invoices_on_hold", "invoice_summary"]
    assert answer.citations[0]["view"] == "kl.v_invoice"


def test_correlation_tag_cannot_hide_a_financial_filter(service):
    svc, backend = service
    query = "Number of held invoices?"
    assert svc.ask(VISIBLE, query + " [request-id:" + "a" * 32 + "]").value == 2
    backend.calls.clear()
    assert svc.ask(VISIBLE, query + " [request-id:USD]").route == "clarify"
    assert not backend.calls


def test_raw_metric_does_not_label_a_capped_page_as_complete():
    page = MetricEvidence(
        "invoices_on_hold",
        "kl.v_metric_invoices_on_hold",
        ({"total_amount_eur": 10},) * 50,
        "total_amount_eur",
    )
    assert metric_value(page) is None


@pytest.mark.anyio
async def test_authenticated_mcp_ask_keeps_counts_units_and_clarifications(service):
    svc, backend = service
    app = build_app(
        svc,
        issuer=support.ISSUER,
        jwks=support.jwks_cache(),
        users=load_users(),
        sink=MemoryAuditSink(),
    )
    with support.live_server(app) as url:
        async with support.mcp_session(url, support.token_for("ct-buyer", ("buyer",))) as client:
            for question, expected in [
                ("Count invoices not on hold", ("sql", "3", "records")),
                ("Average amount of held invoices", ("sql", "70.00", "EUR")),
                ("Total value of held invoices in CAD", ("clarify", None, None)),
            ]:
                result = await client.call_tool("ask", {"question": question})
                assert not result.is_error
                payload = json.loads(support.result_text(result))
                unit = payload["citations"][0]["unit"] if payload["citations"] else None
                assert (payload["route"], payload["value"], unit) == expected
        async with support.mcp_session(url, support.token_for("ct-nobody", ())) as client:
            result = await client.call_tool("ask", {"question": "Count held invoices"})
            assert json.loads(support.result_text(result))["value"] == "0"
    assert [scope.username for scope, _ in backend.calls] == ["ct-buyer", "ct-buyer", "ct-nobody"]
