"""Gate 3, G3.10 and G3.11: ERPNext holds the sample (task 3.22; spec 8.4 and 3.22 (G3.10, G3.11)).

The numbers come from `ct_hooks.projection.run.summary` (read only) run in the backend container
against data/work/projection/input.jsonl. A test skips, with the reason, when a projection is
running at this moment, the stack or site golden.localhost is not there, the input is missing, or the
site holds no projected purchase order. Nothing is written to ERPNext.
"""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from gate3_support import (
    GOLDEN_SITE,
    INPUT,
    SAMPLE_SIZE,
    WORK,
    Conn,
    bench_value,
    one,
    projection_running,
    rows,
    sample_lines,
)

from ct_loader.project import CONTAINER_INPUT, KINDS

CENT = Decimal("0.01")


@pytest.fixture(scope="module")
def erp() -> dict[str, Any]:
    """The summary of golden.localhost: {"expected": ..., "erp": ..., "mismatch": [...]}."""
    if projection_running():
        pytest.skip("a projection (ct_loader.project) is running now: not checked while it runs")
    if not INPUT.is_file():
        pytest.skip("data/work/projection/input.jsonl is missing: run make project")
    found = bench_value(
        GOLDEN_SITE, "ct_hooks.projection.run.summary", {"input_path": CONTAINER_INPUT}
    )
    if not isinstance(found, dict) or int(found.get("erp", {}).get("pos", 0)) == 0:
        pytest.skip(f"site {GOLDEN_SITE} holds no projected purchase orders")
    return found


def _expected_totals() -> dict[str, int]:
    lines = sample_lines()
    return {
        key: sum(int(line["expected"][key]) for line in lines)
        for key in ("gr", "inv_po", "inv_no_po", "pay")
    }


def test_g3_10_submitted_pos_equal_sample_size(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "Submitted POs = sample size (target 1,500 +/- 0, about 5,000 items)",
    with the sample size set to SAMPLE_SIZE (500) by D13 (ADR-18), and the summary of the
    projection reports no mismatch against its input."""
    lines = sample_lines()
    assert len(lines) == SAMPLE_SIZE
    assert int(erp["erp"]["pos"]) == len(lines)
    assert 1400 <= sum(int(line["items"]) for line in lines) <= 1650  # 1,524 items at 500 POs
    assert erp["mismatch"] == [], erp["mismatch"]


def test_g3_10_receipts_invoices_payments_equal_manifest(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "receipts and invoices per PO equal the sample manifest" (summed over the
    manifest lines of the sample: receipts, invoices with and without a PO link, payments)."""
    expected = _expected_totals()
    numbers = erp["erp"]
    assert int(numbers["receipts"]) == expected["gr"]
    assert int(numbers["invoices_with_po"]) == expected["inv_po"]
    assert int(numbers["invoices_without_po"]) == expected["inv_no_po"]
    assert int(numbers["payments"]) == expected["pay"]


def test_g3_10_po_grand_totals_equal_ont(erp: dict[str, Any], owner: Conn) -> None:
    """G3.10 passes when: "sum of PO grand totals equals `ont` within 0.01 EUR"."""
    keys = [str(line["po"]) for line in sample_lines()]
    total = one(
        owner,
        "SELECT coalesce(sum(grand_total_eur), 0) FROM ont.purchase_order WHERE id = ANY(%s)",
        (keys,),
    )
    assert abs(Decimal(str(erp["erp"]["po_grand_total"])) - Decimal(total)) <= CENT


def test_g3_10_r4_invoices_have_no_po_link(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "R4 invoices have no PO link and `po_required = No`"."""
    numbers = erp["erp"]
    assert str(numbers["po_required"]) == "No"
    assert int(numbers["invoices_without_po"]) == _expected_totals()["inv_no_po"]


def test_g3_10_nothing_posted_outside_fy_2017_2019(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "0 postings outside FY 2017-2019" (GL Entry and Stock Ledger Entry)."""
    assert int(erp["erp"]["outside_gl_window"]) == 0
    assert int(erp["erp"]["outside_stock_window"]) == 0


def test_g3_10_every_document_has_scenario_ts(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "every document has `ct_scenario_ts`"."""
    assert int(erp["erp"]["docs_without_scenario_ts"]) == 0


def test_g3_10_live_window_has_open_pos_and_unpaid_invoices(erp: dict[str, Any]) -> None:
    """G3.10 passes when: "live window (after the cutover) has open POs and unpaid invoices
    (count > 0 each, numbers recorded)". The numbers recorded in the sample summary
    (data/work/sample_summary.json) are the manifest's; ERPNext must report both counts above 0."""
    assert int(erp["erp"]["open_pos"]) > 0
    assert int(erp["erp"]["unpaid_invoices"]) > 0


def test_g3_10_external_id_has_one_row_per_projected_document(
    erp: dict[str, Any], owner: Conn
) -> None:
    """G3.10 passes when: "`ont.external_id` has one row per projected document" (rows of system
    erpnext equal the lines of data/work/erp-out/<load>/mapping.jsonl per doctype, for every doctype
    the ingest stage maps: ct_loader.project KINDS, i.e. purchase orders, receipts, invoices and
    payment entries)."""
    mappings = sorted(WORK.glob("erp-out/*/mapping.jsonl"), key=lambda p: p.stat().st_mtime)
    if not mappings:
        pytest.skip(
            "no mapping.jsonl under data/work/erp-out: the projection has not run to the end"
        )
    kinds = {doctype for doctype, _table in KINDS.values()}
    lines = [
        json.loads(x) for x in mappings[-1].read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    wanted = Counter(line["doctype"] for line in lines if line["doctype"] in kinds)
    counts = {
        str(doctype): int(n)
        for doctype, n in rows(
            owner,
            "SELECT external_type, count(*) FROM ont.external_id WHERE system = 'erpnext' "
            "GROUP BY 1",
        )
    }
    if sum(counts.values()) == 0:
        pytest.skip("the ingest stage has not run: ont.external_id has no erpnext rows")
    assert counts == dict(wanted), (
        f"external_id per doctype {dict(sorted(counts.items()))} "
        f"({sum(counts.values())} rows) != mapping {dict(sorted(wanted.items()))} "
        f"({sum(wanted.values())} documents)"
    )


def test_g3_11_rerun_would_create_nothing(erp: dict[str, Any]) -> None:
    """G3.11 passes when: "a second projection run creates 0 documents". A second run writes, so
    this test reads the evidence instead: the summary has no mismatch (every input document is
    in ERPNext once), which is what the run's existing-key lookup relies on to create 0."""
    assert erp["mismatch"] == []
    expected = erp["expected"]
    numbers = erp["erp"]
    assert int(numbers["pos"]) == int(expected["pos"])
    assert int(numbers["receipts"]) == int(expected["receipts"])
    assert int(numbers["payments"]) == int(expected["payments"])
