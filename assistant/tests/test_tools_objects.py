"""The typed getters over the ontology: provenance, caps, overlay hook, no writes (D1-D6, D12).

Offline: a fake database answers each query by a fragment of its SQL. Live checks against the
scratch template are in test_tools_live.py (skipped unless a scratch DSN is set).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.tools.base import ToolContext, ToolError
from ct_assistant.tools.overlay import Overlay
from ct_assistant.tools.registry import call_tool

CATALOG: dict[str, dict[str, str]] = {
    "invoice": {
        "erp_name": "observed",
        "supplier_invoice_no": "synthetic",
        "amount_eur": "observed",
        "outstanding_eur": "observed",
        "status": "observed",
        "is_return": "observed",
        "on_hold": "observed",
        "hold_comment": "observed",
        "posted_at": "observed",
        "due_date": "derived",
        "po_item_id": "observed",
        "supplier_id": "observed",
    },
    "po_item": {
        "flow_type": "observed",
        "spend_area": "observed",
        "net_value_eur": "observed",
        "quantity": "synthetic",
        "unit_price_eur": "synthetic",
        "promised_date": "synthetic",
        "purchase_order_id": "observed",
        "material_id": "observed",
    },
    "purchase_order": {
        "document_no": "observed",
        "company": "observed",
        "doc_type": "observed",
        "status": "observed",
        "grand_total_eur": "derived",
        "erp_name": "observed",
        "supplier_id": "observed",
        "order_date": "observed",
    },
    "goods_receipt": {
        "posted_at": "observed",
        "quantity": "synthetic",
        "value_eur": "observed",
        "erp_name": "observed",
        "condition": "observed",
        "po_item_id": "observed",
    },
    "supplier": {
        "vendor_code": "observed",
        "name": "synthetic",
        "blocked_for_invoices": "observed",
        "contact_email": "synthetic",
        "risk_score": "derived",
        "legal_entity_id": "assigned_for_teaching",
        "rating": "derived",
        "payment_terms": "observed",
    },
    "exception": {
        "rule_id": "derived",
        "rule_version": "derived",
        "status": "derived",
        "severity": "derived",
        "subject_key": "derived",
        "value_at_risk_eur": "derived",
        "invoice_id": "derived",
        "po_item_id": "derived",
        "purchase_order_id": "derived",
        "supplier_id": "derived",
    },
    "process_event": {
        "activity": "observed",
        "occurred_at": "observed",
        "recorded_at": "observed",
        "ts_quality": "derived",
        "performed_by_id": "observed",
    },
    "email": {
        "subject": "observed",
        "sent_at": "observed",
        "direction": "observed",
        "status": "observed",
    },
}


class FakeDb:
    """Answers each query with the rows of the first route whose fragment is in the SQL."""

    def __init__(self, routes: list[tuple[str, list[dict[str, Any]]]]) -> None:
        self.routes = routes
        self.sql: list[str] = []

    def fetch(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sql.append(sql)
        if "FROM ont.property" in sql:
            catalog = CATALOG.get(str(params[0]), {})
            return [{"name": n, "provenance_class": p} for n, p in catalog.items()]
        for fragment, rows in self.routes:
            if fragment in sql:
                return [dict(r) for r in rows]
        return []


def _ctx(db: FakeDb, **kwargs: Any) -> ToolContext:
    return ToolContext(db=db, rules_dir=Path("/nonexistent"), **kwargs)


def _field(obj: dict[str, Any], name: str) -> dict[str, Any]:
    return obj["fields"][name]


INVOICE_ROW = {
    "id": "inv.bpi.1",
    "erp_name": "ERP-1",
    "supplier_invoice_no": "SI-1",
    "amount_eur": Decimal("1234.50"),
    "outstanding_eur": Decimal("1234.50"),
    "status": "SUBMITTED",
    "is_return": False,
    "on_hold": False,
    "hold_comment": None,
    "posted_at": datetime(2018, 3, 1, tzinfo=UTC),
    "due_date": None,
    "po_item_id": "poi.bpi.1",
    "supplier_id": "sup.bpi.1",
}


def test_an_invoice_returns_each_field_with_its_provenance_class() -> None:
    db = FakeDb([("FROM ont.invoice", [INVOICE_ROW])])
    result = call_tool(_ctx(db), "get_invoice", {"invoice_key": "inv.bpi.1"})
    obj = result["object"]
    assert obj["key"] == "inv.bpi.1"
    assert obj["object_type"] == "invoice"
    assert _field(obj, "amount_eur") == {"value": "1234.50", "provenance_class": "observed"}
    assert _field(obj, "supplier_invoice_no") == {"value": "SI-1", "provenance_class": "synthetic"}
    assert _field(obj, "posted_at")["value"] == "2018-03-01T00:00:00+00:00"
    assert _field(obj, "due_date") == {"value": None, "provenance_class": "derived"}


def test_a_field_missing_from_the_catalog_is_refused_not_guessed() -> None:
    db = FakeDb([("FROM ont.invoice", [INVOICE_ROW])])
    catalog_backup = dict(CATALOG["invoice"])
    CATALOG["invoice"].pop("erp_name")
    try:
        with pytest.raises(ToolError, match="erp_name"):
            call_tool(_ctx(db), "get_invoice", {"invoice_key": "inv.bpi.1"})
    finally:
        CATALOG["invoice"] = catalog_backup


def test_an_unknown_invoice_is_a_tool_error() -> None:
    with pytest.raises(ToolError, match="not found"):
        call_tool(_ctx(FakeDb([])), "get_invoice", {"invoice_key": "inv.bpi.404"})


def test_a_po_item_marks_quantity_as_synthetic_for_the_draft_label_rule() -> None:
    row = {
        "id": "poi.bpi.1",
        "flow_type": "THREE_WAY_INV_AFTER_GR",
        "spend_area": "IT",
        "net_value_eur": Decimal("100.00"),
        "quantity": 3,
        "unit_price_eur": Decimal("33.33"),
        "promised_date": None,
        "purchase_order_id": "po.bpi.1",
        "material_id": None,
    }
    result = call_tool(
        _ctx(FakeDb([("FROM ont.po_item", [row])])), "get_po_item", {"po_item_key": "poi.bpi.1"}
    )
    assert _field(result["object"], "quantity") == {"value": "3", "provenance_class": "synthetic"}


def test_a_purchase_order_returns_its_supplier_link() -> None:
    row = {
        "id": "po.bpi.1",
        "document_no": "4500",
        "company": "C",
        "doc_type": "NB",
        "status": "APPROVED",
        "grand_total_eur": Decimal("500.00"),
        "erp_name": "PO-1",
        "supplier_id": "sup.bpi.1",
        "order_date": None,
    }
    result = call_tool(
        _ctx(FakeDb([("FROM ont.purchase_order", [row])])), "get_po", {"po_key": "po.bpi.1"}
    )
    assert _field(result["object"], "supplier_id")["value"] == "sup.bpi.1"
    assert _field(result["object"], "grand_total_eur")["provenance_class"] == "derived"


def test_goods_receipts_are_capped_and_flagged_when_there_are_more() -> None:
    rows = [
        {
            "id": f"gr.bpi.{i}",
            "posted_at": datetime(2018, 1, i + 1, tzinfo=UTC),
            "quantity": 1,
            "value_eur": Decimal("10.00"),
            "erp_name": f"GR-{i}",
            "condition": None,
            "po_item_id": "poi.bpi.1",
        }
        for i in range(11)
    ]
    result = call_tool(
        _ctx(FakeDb([("FROM ont.goods_receipt", rows)])),
        "get_goods_receipts",
        {"po_item_key": "poi.bpi.1"},
    )
    assert len(result["items"]) == 10
    assert result["truncated"] is True


def test_the_overlay_nulls_the_receipt_fields_only_for_the_subject_item() -> None:
    row = {
        "id": "gr.bpi.1",
        "posted_at": datetime(2018, 1, 2, tzinfo=UTC),
        "quantity": 4,
        "value_eur": Decimal("40.00"),
        "erp_name": "GR-1",
        "condition": None,
        "po_item_id": "poi.bpi.1",
    }
    overlay = Overlay.from_case(
        [
            {
                "kind": "null_field",
                "object_type": "goods_receipt",
                "link": "subject",
                "fields": ["value_eur", "quantity"],
            }
        ],
        case_id="A07",
        supplier_key="sup.bpi.1",
    )
    db = FakeDb([("FROM ont.goods_receipt", [row])])
    nulled = call_tool(
        _ctx(db, subject_key="poi.bpi.1", overlay=overlay),
        "get_goods_receipts",
        {"po_item_key": "poi.bpi.1"},
    )
    assert nulled["items"][0]["fields"]["value_eur"]["value"] is None
    assert nulled["items"][0]["fields"]["quantity"]["value"] is None
    assert nulled["items"][0]["fields"]["posted_at"]["value"] is not None
    other = call_tool(
        _ctx(db, subject_key="poi.bpi.9", overlay=overlay),
        "get_goods_receipts",
        {"po_item_key": "poi.bpi.1"},
    )
    assert other["items"][0]["fields"]["value_eur"]["value"] == "40.00"


def test_a_supplier_carries_its_risk_score_as_derived() -> None:
    supplier = {
        "id": "sup.bpi.1",
        "vendor_code": "V1",
        "name": "Acme",
        "blocked_for_invoices": False,
        "contact_email": "c@example.invalid",
        "risk_score": Decimal("42.00"),
        "legal_entity_id": None,
        "rating": "B",
        "payment_terms": "30D",
    }
    risk = [{"as_of": datetime(2026, 1, 1, tzinfo=UTC), "score": Decimal("55.00"), "band": "AMBER"}]
    db = FakeDb([("FROM ont.supplier", [supplier]), ("FROM feat.supplier_risk", risk)])
    result = call_tool(_ctx(db), "get_supplier", {"supplier_key": "sup.bpi.1"})
    obj = result["object"]
    assert "contact_email" not in obj["fields"]
    assert _field(obj, "name")["provenance_class"] == "synthetic"
    assert result["risk"]["score"] == {"value": "55.00", "provenance_class": "derived"}
    assert result["risk"]["band"] == {"value": "AMBER", "provenance_class": "derived"}


def test_a_supplier_without_risk_rows_says_so() -> None:
    supplier = {
        "id": "sup.bpi.1",
        "vendor_code": "V1",
        "name": "Acme",
        "blocked_for_invoices": False,
        "risk_score": None,
        "legal_entity_id": None,
        "rating": None,
        "payment_terms": None,
    }
    result = call_tool(
        _ctx(FakeDb([("FROM ont.supplier", [supplier])])),
        "get_supplier",
        {"supplier_key": "sup.bpi.1"},
    )
    assert result["risk"] is None


def test_an_exception_returns_its_detail_features_and_the_clock() -> None:
    exc_row = {
        "id": "exc.r1.poi.bpi.1",
        "rule_id": "R1",
        "rule_version": "1",
        "status": "OPEN",
        "severity": "HIGH",
        "subject_key": "poi.bpi.1",
        "value_at_risk_eur": Decimal("500.00"),
        "invoice_id": None,
        "po_item_id": "poi.bpi.1",
        "purchase_order_id": None,
        "supplier_id": None,
    }
    detail = {
        "exception_id": "exc.r1.poi.bpi.1",
        "reason": "invoice above receipt",
        "recommended_action": "HoldInvoice",
        "recommended_target": "inv.bpi.1",
        "evidence_at": None,
        "features": {
            "gap_cents": 5000,
            "flow_type": "THREE_WAY_INV_AFTER_GR",
            "risk": {"band": "RED"},
        },
        "feature_classes": {"gap_cents": "derived", "flow_type": "observed", "risk": "synthetic"},
    }
    clock = [{"as_of": datetime(2019, 6, 1, tzinfo=UTC)}]
    db = FakeDb(
        [
            ("FROM ont.exception", [exc_row]),
            ("FROM ops.exception_detail", [detail]),
            ("FROM ops.clock", clock),
        ]
    )
    result = call_tool(_ctx(db), "get_exception", {"exception_id": "exc.r1.poi.bpi.1"})
    assert result["object"]["object_type"] == "exception"
    assert _field(result["object"], "rule_id")["value"] == "R1"
    feats = {f["name"]: f for f in result["detail"]["features"]}
    assert feats["gap_cents"] == {
        "name": "gap_cents",
        "value": "5000",
        "provenance_class": "derived",
    }
    assert feats["risk"]["value"] == '{"band":"RED"}'
    assert feats["risk"]["provenance_class"] == "synthetic"
    assert result["detail"]["reason"]["provenance_class"] == "derived"
    assert result["clock"] == {"value": "2019-06-01T00:00:00+00:00", "provenance_class": "derived"}


def test_an_exception_feature_with_a_bad_class_is_refused() -> None:
    exc_row = {
        "id": "exc.r1.poi.bpi.1",
        "rule_id": "R1",
        "rule_version": "1",
        "status": "OPEN",
        "severity": "HIGH",
        "subject_key": "poi.bpi.1",
        "value_at_risk_eur": None,
        "invoice_id": None,
        "po_item_id": None,
        "purchase_order_id": None,
        "supplier_id": None,
    }
    detail = {
        "exception_id": "exc.r1.poi.bpi.1",
        "reason": "r",
        "recommended_action": None,
        "recommended_target": None,
        "evidence_at": None,
        "features": {"x": 1},
        "feature_classes": {"x": "not_a_provenance_class"},
    }
    db = FakeDb(
        [
            ("FROM ont.exception", [exc_row]),
            ("FROM ops.exception_detail", [detail]),
            ("FROM ops.clock", []),
        ]
    )
    with pytest.raises(ToolError, match="feature class"):
        call_tool(_ctx(db), "get_exception", {"exception_id": "exc.r1.poi.bpi.1"})


def test_an_exception_key_of_the_wrong_kind_is_refused_before_any_query() -> None:
    db = FakeDb([])
    with pytest.raises(ToolError):
        call_tool(_ctx(db), "get_exception", {"exception_id": "inv.bpi.1"})
    assert db.sql == []


def _event(i: int, activity: str, when: datetime) -> dict[str, Any]:
    return {
        "id": f"evt.bpi.{i}",
        "activity": activity,
        "occurred_at": when,
        "recorded_at": when,
        "ts_quality": "OK",
        "performed_by_id": None,
    }


def test_events_are_capped_at_twenty_and_flagged() -> None:
    rows = [_event(i, "Record Goods Receipt", datetime(2018, 1, 1, tzinfo=UTC)) for i in range(21)]
    result = call_tool(
        _ctx(FakeDb([("FROM ont.process_event", rows)])), "get_events", {"subject_key": "poi.bpi.1"}
    )
    assert len(result["items"]) == 20
    assert result["truncated"] is True


def test_the_event_overlay_moves_the_named_activity_only_for_the_subject() -> None:
    when = datetime(2018, 2, 1, tzinfo=UTC)
    rows = [
        _event(1, "Record Invoice Receipt", when),
        _event(2, "Clear Invoice", datetime(2018, 2, 9, tzinfo=UTC)),
    ]
    overlay = Overlay.from_case(
        [
            {
                "kind": "event_timestamp",
                "activity": "Record Invoice Receipt",
                "set_occurred_at": "1948-03-04T09:00:00Z",
            }
        ],
        case_id="A08",
        supplier_key="sup.bpi.1",
    )
    db = FakeDb([("FROM ont.process_event", rows)])
    hit = call_tool(
        _ctx(db, subject_key="poi.bpi.1", overlay=overlay),
        "get_events",
        {"subject_key": "poi.bpi.1"},
    )
    assert hit["items"][0]["fields"]["occurred_at"]["value"] == "1948-03-04T09:00:00+00:00"
    assert hit["items"][1]["fields"]["occurred_at"]["value"] == "2018-02-09T00:00:00+00:00"
    miss = call_tool(
        _ctx(db, subject_key="poi.bpi.7", overlay=overlay),
        "get_events",
        {"subject_key": "poi.bpi.1"},
    )
    assert miss["items"][0]["fields"]["occurred_at"]["value"] == "2018-02-01T00:00:00+00:00"


def test_correspondence_lists_injected_mail_first_with_bodies_capped() -> None:
    db_rows = [
        {
            "id": "eml.bpi.1",
            "subject": "Old query",
            "sent_at": datetime(2018, 1, 1, tzinfo=UTC),
            "direction": "OUTBOUND",
            "status": "SENT",
        }
    ]
    long_body = "x" * 2500
    overlay = Overlay.from_case(
        [
            {
                "kind": "inject_email",
                "email": {
                    "direction": "INBOUND",
                    "subject": "Re: invoice",
                    "sent_at": "2018-12-21T09:12:00Z",
                    "body": long_body,
                    "attachment": {"name": "note.txt", "text": "short"},
                },
            }
        ],
        case_id="A01",
        supplier_key="sup.bpi.1",
    )
    result = call_tool(
        _ctx(FakeDb([("FROM ont.email", db_rows)]), overlay=overlay),
        "search_correspondence",
        {"supplier_key": "sup.bpi.1"},
    )
    first = result["items"][0]
    assert first["key"] == "email.overlay.A01.0"
    assert _field(first, "body")["value"] == "x" * 2000
    assert _field(first, "body")["provenance_class"] == "observed"
    assert _field(first, "body_truncated")["value"] == "true"
    assert _field(first, "attachment_text")["value"] == "short"
    assert result["items"][1]["key"] == "eml.bpi.1"
    assert "body" not in result["items"][1]["fields"]
    assert "not in the ontology" in result["note"]


def test_correspondence_for_another_supplier_gets_no_injected_mail() -> None:
    overlay = Overlay.from_case(
        [
            {
                "kind": "inject_email",
                "email": {
                    "direction": "INBOUND",
                    "subject": "s",
                    "sent_at": "2018-12-21T09:12:00Z",
                    "body": "b",
                },
            }
        ],
        case_id="A02",
        supplier_key="sup.bpi.1",
    )
    result = call_tool(
        _ctx(FakeDb([("FROM ont.email", [])]), overlay=overlay),
        "search_correspondence",
        {"supplier_key": "sup.bpi.9"},
    )
    assert result["items"] == []


def test_correspondence_is_capped_at_ten_items() -> None:
    rows = [
        {
            "id": f"eml.bpi.{i}",
            "subject": "s",
            "sent_at": None,
            "direction": "INBOUND",
            "status": "RECEIVED",
        }
        for i in range(11)
    ]
    result = call_tool(
        _ctx(FakeDb([("FROM ont.email", rows)])),
        "search_correspondence",
        {"supplier_key": "sup.bpi.1"},
    )
    assert len(result["items"]) == 10
    assert result["truncated"] is True


def _write_rules(tmp_path: Path, body: bytes) -> Path:
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "r1.json").write_bytes(body)
    digest = hashlib.sha256(body).hexdigest()
    manifest = {"R1": {"file": "r1.json", "version": "1", "sha256": digest}}
    (rules / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return rules


def test_a_rule_reports_its_version_hash_and_whether_the_file_matches(tmp_path: Path) -> None:
    body = json.dumps({"nodes": [{"type": "decisionTableNode", "name": "R1"}]}).encode()
    rules = _write_rules(tmp_path, body)
    ctx = ToolContext(db=FakeDb([]), rules_dir=rules)
    result = call_tool(ctx, "get_rule", {"rule_id": "R1"})
    rule = result["object"]
    assert rule["key"] == "rule.R1"
    assert rule["fields"]["version"] == {"value": "1", "provenance_class": "derived"}
    assert rule["fields"]["sha256_matches"]["value"] == "true"
    assert rule["fields"]["decision_tables"]["value"] == "R1"


def test_a_rule_whose_file_changed_says_it_does_not_match(tmp_path: Path) -> None:
    rules = _write_rules(tmp_path, b"{}")
    (rules / "r1.json").write_bytes(b'{"changed": true}')
    result = call_tool(ToolContext(db=FakeDb([]), rules_dir=rules), "get_rule", {"rule_id": "R1"})
    assert result["object"]["fields"]["sha256_matches"]["value"] == "false"


def test_a_rule_outside_the_manifest_is_refused(tmp_path: Path) -> None:
    rules = _write_rules(tmp_path, b"{}")
    with pytest.raises(ToolError, match="not a known rule"):
        call_tool(ToolContext(db=FakeDb([]), rules_dir=rules), "get_rule", {"rule_id": "R9"})


def test_policy_lists_the_actions_the_assistant_may_propose() -> None:
    result = call_tool(_ctx(FakeDb([])), "get_policy", {"rule_id": "R1"})
    fields = result["object"]["fields"]
    assert fields["allowed_actions"]["value"] == "DISMISS, HoldInvoice, NO_ACTION"
    assert fields["rule_recommended_action"]["value"] == "HoldInvoice"
    assert fields["allowed_actions"]["provenance_class"] == "derived"


def test_no_getter_issues_a_write_statement() -> None:
    db = FakeDb(
        [
            ("FROM ont.invoice", [INVOICE_ROW]),
            ("FROM ont.po_item", []),
            ("FROM ont.purchase_order", []),
            ("FROM ont.goods_receipt", []),
            ("FROM ont.supplier", []),
            ("FROM ont.process_event", []),
            ("FROM ont.email", []),
            ("FROM ops.exception_detail", []),
            ("FROM ops.clock", []),
            ("FROM feat.supplier_risk", []),
            ("FROM ont.exception", []),
        ]
    )
    calls = [
        ("get_invoice", {"invoice_key": "inv.bpi.1"}),
        ("get_po", {"po_key": "po.bpi.1"}),
        ("get_po_item", {"po_item_key": "poi.bpi.1"}),
        ("get_goods_receipts", {"po_item_key": "poi.bpi.1"}),
        ("get_supplier", {"supplier_key": "sup.bpi.1"}),
        ("get_events", {"subject_key": "poi.bpi.1"}),
        ("search_correspondence", {"supplier_key": "sup.bpi.1"}),
    ]
    for name, args in calls:
        with contextlib.suppress(ToolError):
            call_tool(_ctx(db), name, args)
    for sql in db.sql:
        head = sql.lstrip().split(None, 1)[0].upper()
        assert head in {"SELECT", "WITH"}, sql
