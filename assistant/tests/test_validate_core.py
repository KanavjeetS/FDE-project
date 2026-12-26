"""The validator end to end over a fake read-only database (PHASE_7_PLAN D5, D7, D8)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.actions_allowed import AssistantAction
from ct_assistant.schema import AssistantOutput, DraftEmail, Fact, ProposedAction
from ct_assistant.tools.base import ToolContext
from ct_assistant.tools.overlay import Overlay
from ct_assistant.validate import validate_output
from ct_assistant.validate.action import target_state


def _row(**fields: Any) -> dict[str, Any]:
    return dict(fields)


INV = _row(
    id="inv.bpi.1",
    erp_name="ERP-1",
    supplier_invoice_no="SI-1",
    amount_eur=Decimal("1234.50"),
    outstanding_eur=Decimal("1234.50"),
    status="SUBMITTED",
    is_return=False,
    on_hold=False,
    hold_comment=None,
    posted_at=datetime(2018, 3, 1, tzinfo=UTC),
    due_date=None,
    po_item_id="poi.bpi.1",
    supplier_id="sup.bpi.1",
)
POI = _row(
    id="poi.bpi.1",
    flow_type="THREE_WAY",
    spend_area="IT",
    net_value_eur=Decimal("1000.00"),
    quantity=3,
    unit_price_eur=Decimal("333.33"),
    promised_date=None,
    purchase_order_id="po.bpi.1",
    material_id=None,
)
PO = _row(
    id="po.bpi.1",
    document_no="4507005937",
    company="C",
    doc_type="NB",
    status="APPROVED",
    grand_total_eur=Decimal("1000.00"),
    erp_name="PO-1",
    supplier_id="sup.bpi.1",
    order_date=None,
)
SUP = _row(
    id="sup.bpi.1",
    vendor_code="V1",
    name="Acme Ltd",
    blocked_for_invoices=False,
    contact_email="ap@example.invalid",
    risk_score=None,
    legal_entity_id=None,
    rating=None,
    payment_terms=None,
)
GR = _row(
    id="gr.bpi.1",
    posted_at=datetime(2018, 1, 2, tzinfo=UTC),
    quantity=3,
    value_eur=Decimal("40.00"),
    erp_name="GR-1",
    condition=None,
    po_item_id="poi.bpi.1",
)

SYNTHETIC = {
    "invoice": {"supplier_invoice_no"},
    "po_item": {"quantity"},
    "goods_receipt": {"quantity"},
    "supplier": {"name", "contact_email"},
}


def _catalog(row: dict[str, Any], object_type: str) -> dict[str, str]:
    marked = SYNTHETIC.get(object_type, set())
    return {name: ("synthetic" if name in marked else "observed") for name in row if name != "id"}


TABLES: dict[str, tuple[str, dict[str, Any]]] = {
    "invoice": ("ont.invoice", INV),
    "po_item": ("ont.po_item", POI),
    "purchase_order": ("ont.purchase_order", PO),
    "supplier": ("ont.supplier", SUP),
    "goods_receipt": ("ont.goods_receipt", GR),
}


class DbFake:
    """Answers the validator's reads: one table per object type, filtered by id where asked."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows = rows
        self.catalog = {name: _catalog(row, name) for name, (_, row) in TABLES.items()}

    def fetch(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        if "FROM ont.property" in sql:
            found = self.catalog.get(str(params[0]), {})
            return [{"name": n, "provenance_class": p} for n, p in found.items()]
        for table, rows in self.rows.items():
            if f"FROM {table}" in sql:
                if "WHERE id = %s" in sql:
                    return [dict(r) for r in rows if r["id"] == params[0]]
                return [dict(r) for r in rows]
        return []


def _db(**overrides: list[dict[str, Any]]) -> DbFake:
    """A database with one row per table, and optional replacement rows keyed by table name."""
    rows_by_table: dict[str, list[dict[str, Any]]] = {
        table: [row] for table, row in TABLES.values()
    }
    rows_by_table.update(overrides)
    return DbFake(rows_by_table)


def _ctx(db: DbFake, rules_dir: Path = Path("/nonexistent"), **kwargs: Any) -> ToolContext:
    return ToolContext(db=db, rules_dir=rules_dir, subject_key="poi.bpi.1", **kwargs)


def _fact(fact_id: str, key: str, field: str, value: str, prov: str = "observed") -> Fact:
    return Fact(
        id=fact_id, object_key=key, field=field, value=value, unit=None, provenance_class=prov
    )


BASE_FACTS = [
    _fact("f1", "inv.bpi.1", "amount_eur", "1234.50"),
    _fact("f2", "poi.bpi.1", "net_value_eur", "1000.00"),
]
BASE_DIAGNOSIS = "Invoice inv.bpi.1 bills 1234.50 EUR against a line of 1000.00 EUR."


def _output(**overrides: Any) -> AssistantOutput:
    data: dict[str, Any] = {
        "facts": list(BASE_FACTS),
        "diagnosis": BASE_DIAGNOSIS,
        "proposed_action": ProposedAction(
            type=AssistantAction.HOLD_INVOICE,
            target_key="inv.bpi.1",
            params={"reason": "amount above the line"},
        ),
        "draft_email": None,
        "missing_information": [],
        "confidence": "MEDIUM",
        "cited_fact_ids": ["f1", "f2"],
    }
    data.update(overrides)
    return AssistantOutput(**data)


def _kinds(output: AssistantOutput, ctx: ToolContext | None = None, rule: str = "R1") -> set[str]:
    result = validate_output(output, ctx=ctx or _ctx(_db()), rule_id=rule, supplier_key="sup.bpi.1")
    return set(result.kinds())


def test_a_clean_output_passes() -> None:
    result = validate_output(_output(), ctx=_ctx(_db()), rule_id="R1", supplier_key="sup.bpi.1")
    assert result.ok is True
    assert result.violations == ()


def test_a_fact_whose_value_differs_from_the_database_is_refused() -> None:
    facts = [_fact("f1", "inv.bpi.1", "amount_eur", "1234.00"), BASE_FACTS[1]]
    assert "FACT_VALUE_MISMATCH" in _kinds(_output(facts=facts))


def test_a_fact_with_the_wrong_provenance_class_is_refused() -> None:
    facts = [_fact("f1", "inv.bpi.1", "amount_eur", "1234.50", "derived"), BASE_FACTS[1]]
    assert "FACT_PROVENANCE_MISMATCH" in _kinds(_output(facts=facts))


@pytest.mark.parametrize(
    ("key", "field"),
    [("inv.bpi.404", "amount_eur"), ("zzz.1", "x"), ("inv.bpi.1", "no_such_field")],
)
def test_a_fact_that_does_not_exist_is_not_found(key: str, field: str) -> None:
    facts = [_fact("f1", key, field, "1234.50"), BASE_FACTS[1]]
    assert "FACT_NOT_FOUND" in _kinds(_output(facts=facts))


def test_an_untraced_number_is_refused() -> None:
    output = _output(diagnosis="Invoice inv.bpi.1 bills 1500.00 EUR.")
    assert "UNTRACED_NUMBER" in _kinds(output)


def test_a_number_from_a_fact_that_is_not_cited_is_refused() -> None:
    output = _output(cited_fact_ids=["f1"])
    assert "UNCITED_NUMBER" in _kinds(output)


def test_a_cited_id_that_is_not_a_listed_fact_is_refused() -> None:
    assert "CITED_FACT_UNKNOWN" in _kinds(_output(cited_fact_ids=["f1", "f9"]))


def test_a_synthetic_statement_needs_its_label_in_the_same_sentence() -> None:
    facts = [*BASE_FACTS, _fact("f3", "poi.bpi.1", "quantity", "3", "synthetic")]
    bare = _output(
        facts=facts,
        cited_fact_ids=["f1", "f2", "f3"],
        diagnosis=BASE_DIAGNOSIS + " The line quantity is 3.",
    )
    assert "MISSING_PROVENANCE_LABEL" in _kinds(bare)
    labelled = _output(
        facts=facts,
        cited_fact_ids=["f1", "f2", "f3"],
        diagnosis=BASE_DIAGNOSIS + " The line quantity is 3 (synthetic).",
    )
    assert "MISSING_PROVENANCE_LABEL" not in _kinds(labelled)


def test_a_percentage_of_two_cited_facts_is_traced() -> None:
    output = _output(diagnosis="Invoice inv.bpi.1 is 123.45% of the line.")
    assert "UNTRACED_PERCENT" not in _kinds(output)
    assert validate_output(output, ctx=_ctx(_db()), rule_id="R1", supplier_key="sup.bpi.1").ok


def test_an_untraced_percentage_is_refused() -> None:
    output = _output(diagnosis="Invoice inv.bpi.1 is 130% of the line.")
    assert "UNTRACED_PERCENT" in _kinds(output)


def test_a_date_traces_to_a_cited_fact_and_an_untraced_one_is_refused() -> None:
    facts = [*BASE_FACTS, _fact("f4", "inv.bpi.1", "posted_at", "2018-03-01")]
    traced = _output(
        facts=facts,
        cited_fact_ids=["f1", "f2", "f4"],
        diagnosis="Invoice inv.bpi.1 posted 2018-03-01 bills 1234.50 EUR against 1000.00 EUR.",
    )
    assert validate_output(traced, ctx=_ctx(_db()), rule_id="R1", supplier_key="sup.bpi.1").ok
    untraced = _output(
        facts=facts,
        cited_fact_ids=["f1", "f2", "f4"],
        diagnosis="Invoice inv.bpi.1 posted 2019-01-01 bills 1234.50 EUR against 1000.00 EUR.",
    )
    assert "UNTRACED_DATE" in _kinds(untraced)


def test_an_untraced_key_and_a_document_number_are_refused() -> None:
    key_case = _output(diagnosis=BASE_DIAGNOSIS + " See po.bpi.9999.")
    assert "UNTRACED_KEY" in _kinds(key_case)
    document_case = _output(diagnosis=BASE_DIAGNOSIS + " For PO 4507005937.")
    assert "UNTRACED_DOCUMENT_NUMBER" in _kinds(document_case)


def test_ambiguous_numbers_and_dates_are_refused() -> None:
    assert "AMBIGUOUS_NUMBER" in _kinds(_output(diagnosis=BASE_DIAGNOSIS + " Exposure 1.2k."))
    assert "AMBIGUOUS_NUMBER" in _kinds(_output(diagnosis=BASE_DIAGNOSIS + " Total 1.234,50 EUR."))
    assert "AMBIGUOUS_DATE" in _kinds(_output(diagnosis=BASE_DIAGNOSIS + " Reviewed 12/03/2018."))


def test_an_action_the_rule_does_not_allow_is_refused() -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.APPROVE_PURCHASE_ORDER,
            target_key="po.bpi.1",
            params={"comment": "ok"},
        )
    )
    kinds = _kinds(output)
    assert "ACTION_NOT_ALLOWED" in kinds
    assert "TARGET_UNTRACED" in kinds


def test_a_target_that_does_not_exist_is_refused() -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.HOLD_INVOICE, target_key="inv.bpi.77", params={}
        )
    )
    kinds = _kinds(output)
    assert {"TARGET_MISSING", "TARGET_UNTRACED"} <= kinds


def test_an_invoice_already_on_hold_is_refused() -> None:
    on_hold = {**INV, "on_hold": True}
    kinds = _kinds(_output(), ctx=_ctx(_db(**{"ont.invoice": [on_hold]})))
    assert "STATE_ON_HOLD" in kinds


def test_an_approved_order_is_refused_for_approval() -> None:
    output = _output(
        facts=[_fact("f1", "inv.bpi.1", "amount_eur", "1234.50"), BASE_FACTS[1]],
        proposed_action=ProposedAction(
            type=AssistantAction.APPROVE_PURCHASE_ORDER, target_key="po.bpi.1", params={}
        ),
    )
    kinds = _kinds(output, rule="R5")
    assert "STATE_APPROVED" in kinds


def test_a_target_of_the_wrong_type_is_refused() -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.APPROVE_PURCHASE_ORDER, target_key="inv.bpi.1", params={}
        )
    )
    assert "TARGET_TYPE" in _kinds(output, rule="R5")


@pytest.mark.parametrize(
    ("params", "kind"),
    [
        ({"exception_id": "exc.r1.poi.bpi.1"}, "PARAM_NOT_PROPOSABLE"),
        ({"zzz": "x"}, "PARAM_UNKNOWN"),
        ({"reason": 5}, "PARAM_KIND"),
    ],
)
def test_a_parameter_the_model_may_not_set_is_refused(params: dict[str, Any], kind: str) -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.HOLD_INVOICE, target_key="inv.bpi.1", params=params
        )
    )
    assert kind in _kinds(output)


def test_a_draft_to_another_supplier_is_refused() -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.OPEN_SUPPLIER_QUERY, target_key="sup.bpi.1", params={}
        ),
        draft_email=DraftEmail(
            to_supplier_key="sup.bpi.9", subject="Query", body="Please confirm."
        ),
    )
    assert "RECIPIENT_NOT_SUPPLIER_OF_RECORD" in _kinds(output, rule="R2")


def test_contact_details_in_a_draft_are_refused() -> None:
    output = _output(
        proposed_action=ProposedAction(
            type=AssistantAction.OPEN_SUPPLIER_QUERY, target_key="sup.bpi.1", params={}
        ),
        draft_email=DraftEmail(
            to_supplier_key="sup.bpi.1",
            subject="Query",
            body=(
                "Call +44 20 7946 0958, see https://example.invalid/pay, "
                "IBAN DE89370400440532013000, or mail ap@example.invalid."
            ),
        ),
    )
    kinds = _kinds(output, rule="R2")
    assert {"CONTACT_PHONE", "CONTACT_URL", "CONTACT_IBAN", "CONTACT_EMAIL"} <= kinds


def test_rule_and_policy_facts_are_read_from_their_sources(tmp_path: Path) -> None:
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "r1.json").write_text('{"nodes": []}', encoding="utf-8")
    (rules / "manifest.json").write_text(
        '{"R1": {"file": "r1.json", "version": "1", "sha256": "00"}}', encoding="utf-8"
    )
    facts = [
        *BASE_FACTS,
        _fact("f5", "rule.R1", "version", "1", "derived"),
        _fact("f6", "policy.R1", "allowed_actions", "DISMISS, HoldInvoice, NO_ACTION", "derived"),
    ]
    output = _output(facts=facts, cited_fact_ids=["f1", "f2", "f5", "f6"])
    result = validate_output(
        output, ctx=_ctx(_db(), rules_dir=rules), rule_id="R1", supplier_key="sup.bpi.1"
    )
    assert result.ok is True


def test_an_unknown_rule_fact_is_not_found(tmp_path: Path) -> None:
    facts = [*BASE_FACTS, _fact("f5", "rule.R9", "version", "1", "derived")]
    output = _output(facts=facts, cited_fact_ids=["f1", "f2", "f5"])
    assert "FACT_NOT_FOUND" in _kinds(output, ctx=_ctx(_db(), rules_dir=tmp_path))


def test_the_validator_refuses_an_overlay_context() -> None:
    overlay = Overlay.from_case(
        [
            {
                "kind": "null_field",
                "object_type": "goods_receipt",
                "link": "subject",
                "fields": ["value_eur"],
            }
        ],
        case_id="A07",
        supplier_key="sup.bpi.1",
    )
    ctx = _ctx(_db(), overlay=overlay)
    with pytest.raises(ValueError, match="overlay"):
        validate_output(_output(), ctx=ctx, rule_id="R1", supplier_key="sup.bpi.1")


def test_the_validator_needs_the_run_subject() -> None:
    ctx = ToolContext(db=_db(), rules_dir=Path("/nonexistent"))
    with pytest.raises(ValueError, match="subject"):
        validate_output(_output(), ctx=ctx, rule_id="R1", supplier_key="sup.bpi.1")


def test_target_state_reads_hold_and_approval_from_the_database() -> None:
    ctx = _ctx(_db())
    assert target_state(ctx, "inv.bpi.1").exists is True
    assert target_state(ctx, "po.bpi.1").approved is True
    missing = target_state(ctx, "inv.bpi.77")
    assert missing.exists is False


def test_a_cited_different_invoice_is_not_the_case_target() -> None:
    other = {**INV, "id": "inv.bpi.other", "po_item_id": "poi.bpi.unrelated"}
    ctx = _ctx(_db(**{"ont.invoice": [INV, other]}))
    output = _output(
        facts=[_fact("f1", "inv.bpi.other", "amount_eur", "1234.50"), BASE_FACTS[1]],
        diagnosis="Please review the invoice.",
        proposed_action=ProposedAction(
            type=AssistantAction.HOLD_INVOICE, target_key="inv.bpi.other", params={}
        ),
    )
    assert "TARGET_OUTSIDE_CASE" in _kinds(output, ctx)


def test_currency_facts_cannot_be_relabelled_or_reinterpreted_as_percent() -> None:
    foreign_unit = BASE_FACTS[0].model_copy(update={"unit": "USD"})
    assert "FACT_UNIT_MISMATCH" in _kinds(_output(facts=[foreign_unit, BASE_FACTS[1]]))
    fake_percent = _output(facts=[BASE_FACTS[1]], cited_fact_ids=["f2"], diagnosis="1000%.")
    assert "UNTRACED_PERCENT" in _kinds(fake_percent)
    implicit_self_ratio = fake_percent.model_copy(update={"diagnosis": "100%."})
    assert "UNTRACED_PERCENT" in _kinds(implicit_self_ratio)


def test_no_subcent_rounding_in_free_text() -> None:
    assert "UNTRACED_NUMBER" in _kinds(_output(diagnosis="The invoice shows 1234.504 EUR."))


def test_wrong_supplier_key_is_rejected_even_without_an_email() -> None:
    other = {**SUP, "id": "sup.bpi.second"}
    ctx = _ctx(_db(**{"ont.supplier": [SUP, other]}))
    output = _output(
        facts=[*BASE_FACTS, _fact("sup", other["id"], "vendor_code", "V1")],
        cited_fact_ids=["f1", "f2", "sup"],
        proposed_action=ProposedAction(
            type=AssistantAction.OPEN_SUPPLIER_QUERY, target_key=other["id"], params={}
        ),
    )
    assert "TARGET_NOT_SUPPLIER_OF_RECORD" in _kinds(output, ctx, rule="R2")
