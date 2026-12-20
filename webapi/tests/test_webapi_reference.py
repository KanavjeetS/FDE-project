"""The reference data copied into the BFF (ct_webapi.reference) matches its sources: the process
nets of ct_conformance and the activity map of logic/config/activities.json."""

from __future__ import annotations

import json
from pathlib import Path

from ct_conformance import nets
from ct_logic import declare
from ct_webapi import reference

ROOT = Path(__file__).resolve().parents[2]
ACTIVITIES = ROOT / "logic" / "config" / "activities.json"


def _activities() -> dict[str, dict[str, list[str]]]:
    loaded: dict[str, dict[str, list[str]]] = json.loads(ACTIVITIES.read_text(encoding="utf-8"))
    return loaded


def _bpi_name(role: str) -> str:
    # the goods receipt activity is named in ct_logic.declare (not in activities.json)
    if role == "GR":
        return declare.GOODS_RECEIPT
    return _activities()[role]["bpi"][0]


def test_the_reference_sequences_are_the_conformance_nets_in_bpi_names() -> None:
    assert set(reference.REFERENCE_SEQUENCES) == set(nets.SEQUENCES)
    for flow, roles in nets.SEQUENCES.items():
        expected = tuple(_bpi_name(role) for role in roles)
        assert reference.REFERENCE_SEQUENCES[flow] == expected, flow


def test_the_goods_receipt_and_invoice_expectations_follow_the_nets() -> None:
    with_gr = {flow for flow, roles in nets.SEQUENCES.items() if "GR" in roles}
    with_invoice = {flow for flow, roles in nets.SEQUENCES.items() if "invoice" in roles}
    assert with_gr == reference.GR_EXPECTED
    assert with_invoice == reference.INVOICE_EXPECTED


def test_the_action_targets_cover_the_five_action_types() -> None:
    assert set(reference.ACTION_TARGET) == {
        "HoldInvoice",
        "ReleaseInvoice",
        "ApprovePurchaseOrder",
        "RaisePurchaseOrder",
        "OpenSupplierQuery",
    }
    assert set(reference.ACTION_PARAMS) == set(reference.ACTION_TARGET)


def test_the_id_shapes_accept_the_ontology_ids_and_refuse_the_rest() -> None:
    assert reference.PO_ID.fullmatch("po.bpi.companyID_0000.2000000005")
    assert reference.EXCEPTION_ID.fullmatch("exc.r1.2000000005_00002")
    assert reference.INVOICE_ID.fullmatch("inv.bpi.2000000005_00002.0001")
    assert reference.SUPPLIER_ID.fullmatch("sup.bpi.vendorID_0003")
    assert not reference.PO_ID.fullmatch("PO.bpi.x")
    assert not reference.SUPPLIER_ID.fullmatch("sup.bpi.x y")


def test_the_severity_ranks_are_ordered() -> None:
    assert reference.SEVERITY_RANK == {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
    assert reference.SEVERITY_NAME == {1: "LOW", 2: "MEDIUM", 3: "HIGH"}


def test_the_erp_links_slug_the_doctype_and_quote_the_name() -> None:
    assert reference.erp_url("http://erp.test", "Purchase Invoice", "PINV-0001") == (
        "http://erp.test/app/purchase-invoice/PINV-0001"
    )
    assert reference.erp_url("http://erp.test", "Purchase Order", "PO 1/2") == (
        "http://erp.test/app/purchase-order/PO%201%2F2"
    )
    assert reference.erp_url("", "Purchase Order", "PO-1") is None
