"""G8.5: a structured question is routed to SQL, and its answer equals a direct SQL total; the B0
retrieval answer is shown wrong by the bench.

The question text goes to the live MCP `ask` tool as ct-buyer. A reference suffix makes each
question
new for the answer cache, so the route is taken live, not read back from a cache row. The direct
total
is a SELECT over the ontology tables (ont.*), with no kl view, so it does not share a code path with
the metric catalogue it checks.
"""

from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_knowledge.bench.common import QUESTIONS_PATH, load_questions
from ct_knowledge.metrics import build as metrics_build
from ct_knowledge.metrics import load_catalog
from ct_knowledge.router import route
from gate8.support import BENCH_JSON, rows

BUYER = "ct-buyer"
CENT = Decimal("0.01")
STRUCTURED = [q for q in load_questions(QUESTIONS_PATH) if q.kind == "structured"]
VENDOR = re.compile(r"vendorID_\d+")

OPEN_INVOICE_SQL = (
    "SELECT COALESCE(SUM(i.outstanding_eur), 0) FROM ont.invoice AS i "
    "JOIN ont.supplier AS s ON s.id = i.supplier_id "
    "WHERE s.vendor_code = %s AND i.outstanding_eur > 0 AND i.status <> 'CANCELLED'"
)
OPEN_PO_SQL = (
    "SELECT COALESCE(SUM(p.grand_total_eur), 0) FROM ont.purchase_order AS p "
    "JOIN ont.supplier AS s ON s.id = p.supplier_id "
    "WHERE s.vendor_code = %s AND p.status NOT IN ('CLOSED', 'CANCELLED')"
)
ON_HOLD_SQL = (
    "SELECT COALESCE(SUM(i.amount_eur), 0) FROM ont.invoice AS i "
    "JOIN ont.supplier AS s ON s.id = i.supplier_id "
    "WHERE s.vendor_code = %s AND i.on_hold"
)
ON_HOLD_SEEDED_SQL = (
    "SELECT COALESCE(SUM(i.amount_eur), 0) FROM ont.invoice AS i"
    " WHERE i.on_hold AND i.erp_name = ANY(%s)"
)
# Written by scripts/seed_on_hold.py when the owner-approved seed holds invoices on learner1.
SEED_RECORD = Path(__file__).resolve().parents[2] / "data" / "work" / "seed_on_hold.json"


def _vendor_code(text: str) -> str:
    found = VENDOR.search(text)
    assert found is not None, "the structured question names no vendor code"
    return found.group(0)


def _direct_total(owner_conn: Any, sql: str, vendor_code: str) -> Decimal:
    found = rows(owner_conn, sql, (vendor_code,))
    return Decimal(str(found[0][0])).quantize(CENT)


def _reference() -> str:
    """Letters only, so the router reads no new id from the suffix."""
    return "".join(char for char in uuid.uuid4().hex if char.isalpha())


def _sql_kind(text: str) -> str:
    """Which catalogue metric a structured question names, as the router sees it."""
    decision = route(text)
    assert decision.kind == "sql", f"the router sent a structured question to {decision.kind}"
    return str(decision.params["metric"])


@pytest.mark.parametrize("question", STRUCTURED, ids=[q.id for q in STRUCTURED])
def test_a_structured_question_is_answered_by_sql_and_equals_the_direct_total(
    question: Any, gateway: Any, owner_conn: Any
) -> None:
    metric = _sql_kind(question.text)
    vendor = _vendor_code(question.text)
    # The direct total of the metric the router picked: the regenerated corpus also asks on-hold
    # totals (Q41..Q45), which must be compared with the on-hold sum, not the open invoice value.
    direct_sql = {
        "open_po_value": OPEN_PO_SQL,
        "open_invoice_value": OPEN_INVOICE_SQL,
        ON_HOLD_METRIC: ON_HOLD_SQL,
    }.get(metric)
    assert direct_sql is not None, f"no direct SQL for the metric {metric}"
    direct = _direct_total(owner_conn, direct_sql, vendor)
    answer = gateway.ask(BUYER, f"{question.text} (gate check {_reference()})")

    assert answer.get("route") == "sql", f"the answer came from the {answer.get('route')} route"
    assert answer.get("value") is not None, "the SQL answer carries no value"
    assert Decimal(str(answer["value"])).quantize(CENT) == direct, "the SQL answer differs from SQL"
    assert direct == question.expected_value, "the generated ground truth differs from SQL"


ON_HOLD_METRIC = "invoices_on_hold"


def test_on_hold_question_routes_to_the_on_hold_metric_with_a_hold_filter() -> None:
    """Offline: the router picks the on-hold metric (not open value or a lookup), and that metric's
    catalogue SQL filters on the hold flag, so a wrong metric cannot pass the live check below."""
    text = "What is the total value of invoices on hold for vendorID_0457?"
    decision = route(text)

    assert decision.kind == "sql"
    assert decision.params["metric"] == ON_HOLD_METRIC
    sql, _ = metrics_build(ON_HOLD_METRIC, decision.params.get("params") or {}, load_catalog())
    assert "on_hold" in sql.lower(), "the on-hold metric SQL does not filter on the hold flag"


def test_an_on_hold_total_is_routed_to_the_on_hold_metric_and_equals_sql(
    gateway: Any, owner_conn: Any
) -> None:
    question = "What is the total value of invoices on hold for vendorID_0457?"
    text = f"{question} (gate check {_reference()})"
    direct = _direct_total(owner_conn, ON_HOLD_SQL, "vendorID_0457")
    answer = gateway.ask(BUYER, text)

    assert answer.get("route") == "sql"
    assert _sql_kind(text) == ON_HOLD_METRIC, (
        "the live question was not routed to the on-hold metric"
    )
    assert Decimal(str(answer["value"])).quantize(CENT) == direct


def test_the_seeded_on_hold_total_equals_the_erpnext_grand_totals(owner_conn: Any) -> None:
    """The seeded invoices, held in ERPNext by the action path, show the same total in ont.

    The names and the ERPNext grand totals come from data/work/seed_on_hold.json (written by
    scripts/seed_on_hold.py). Only those names are summed, so no other held invoice counts. The
    holds reach ont.invoice through the action service (ADR-25) and the reconcile_holds backfill.
    """
    if not SEED_RECORD.is_file():
        pytest.skip(
            "no on-hold seed data: data/work/seed_on_hold.json is absent; run "
            "make seed-on-hold APPLY=yes first"
        )
    seeded = json.loads(SEED_RECORD.read_text("utf-8")).get("invoices") or []
    if not seeded:
        pytest.skip("the on-hold seed record lists no invoices: nothing to compare")
    # A seeded hold may since have been released through the action path (an undo); the release
    # clears ont.invoice.on_hold too (ADR-25). Only the entries ont shows held are compared, so a
    # released seed entry does not break the equality.
    held = {
        str(name)
        for (name,) in rows(
            owner_conn,
            "SELECT erp_name FROM ont.invoice WHERE on_hold AND erp_name = ANY(%s)",
            ([str(entry["erp_name"]) for entry in seeded],),
        )
    }
    if not held:
        pytest.skip("no seeded invoice is held in ont any more: nothing to compare")
    names = sorted(held)
    erp_total = sum(
        (Decimal(str(entry["grand_total"])) for entry in seeded if entry["erp_name"] in held),
        Decimal("0"),
    ).quantize(CENT)
    sql_total = Decimal(str(rows(owner_conn, ON_HOLD_SEEDED_SQL, (names,))[0][0])).quantize(CENT)
    assert sql_total == erp_total, (
        "ont.invoice holds the seeded invoices at a different total than ERPNext recorded"
    )


def test_the_bench_shows_the_b0_retrieval_answer_wrong_and_b6_right() -> None:
    if not BENCH_JSON.is_file():
        pytest.skip("no bench evidence yet: run make bench")
    rows_by_id = {row["id"]: row for row in json.loads(BENCH_JSON.read_text("utf-8"))["rows"]}
    b0 = rows_by_id["B0"]
    b6 = rows_by_id["B6"]

    assert b0["structured_accuracy"] is not None and b0["structured_accuracy"] < 1.0, (
        "B0 must be shown wrong on the structured questions (it sums passages)"
    )
    assert b6["structured_accuracy"] == 1.0, "B6 (router) must answer every structured question"
