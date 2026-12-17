"""Unit tests of the R3 spec: duplicate invoice (Phase 4, task 4.13; PHASE_4_PLAN section 3.4)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r3 import SPEC
from ct_logic.types import RunContext

A_AT = datetime(2018, 5, 1, 10, tzinfo=UTC)
B_AT = datetime(2018, 5, 6, 10, tzinfo=UTC)


def _pair(**changes: Any) -> dict[str, Any]:
    """One row of r3_dup_pairs.sql: the later invoice B2 repeats the number and amount of A1."""
    row: dict[str, Any] = {
        "basis": "SUPPLIER",
        "a_id": "inv.bpi.R3-A1.1",
        "a_posted_at": A_AT,
        "a_amount_eur": Decimal("5000.00"),
        "a_no": "INV-001234",
        "b_id": "inv.bpi.R3-A2.1",
        "b_posted_at": B_AT,
        "b_amount_eur": Decimal("5000.00"),
        "b_no": "INV-001234",
        "b_item_id": "poi.bpi.R3-A2",
        "b_po_id": "po.bpi.R3-A2",
        "b_supplier_id": "sup.bpi.S1",
        "number_exact": True,
        "amount_exact": True,
        "trigram": Decimal("1.0000"),
    }
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R3"
    assert SPEC.subject_type == "invoice"
    assert SPEC.sql_file == "r3_dup_pairs.sql"


def test_params_are_the_thresholds_of_the_run(ctx: RunContext) -> None:
    assert SPEC.params(ctx) == {
        "as_of": ctx.as_of,
        "amount_rel": Decimal("0.005"),
        "window_days": 30,
        "trigram_min": Decimal("0.8"),
    }


def test_the_later_invoice_is_the_subject(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_pair(), ctx)
    assert (cand.subject_type, cand.subject_key) == ("invoice", "inv.bpi.R3-A2.1")
    assert (cand.item_id, cand.po_id, cand.supplier_id) == (
        "poi.bpi.R3-A2",
        "po.bpi.R3-A2",
        "sup.bpi.S1",
    )


def test_inputs_of_an_exact_supplier_pair(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_pair(), ctx)
    assert cand.inputs == {
        "basis": "SUPPLIER",
        "resolve_entities": True,
        "number_exact": True,
        "amount_exact": True,
    }
    decision = ReferenceEngine().decide("R3", cand.inputs)
    assert (decision.severity, decision.reason) == ("HIGH", "EXACT")


def test_a_fuzzy_number_is_medium(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(
        _pair(number_exact=False, amount_exact=False, b_amount_eur=Decimal("6218.60")),
        ctx,
    )
    decision = ReferenceEngine().decide("R3", cand.inputs)
    assert (decision.severity, decision.reason) == ("MEDIUM", "FUZZY")
    assert cand.value_at_risk_eur == Decimal("6218.60")


def test_entity_pair_is_not_fired_when_entities_are_not_resolved(ctx: RunContext) -> None:
    off = replace(ctx, resolve_entities=False)
    cand = SPEC.to_candidate(_pair(basis="ENTITY"), off)
    decision = ReferenceEngine().decide("R3", cand.inputs)
    assert (decision.fire, decision.reason) == (False, "ENTITY_NOT_RESOLVED")


def test_entity_pair_fires_when_entities_are_resolved(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_pair(basis="ENTITY"), ctx)
    assert ReferenceEngine().decide("R3", cand.inputs).severity == "HIGH"


def test_value_evidence_and_action(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_pair(), ctx)
    assert cand.value_at_risk_eur == Decimal("5000.00")
    assert cand.evidence_at == B_AT
    assert cand.evidence["partner_id"] == "inv.bpi.R3-A1.1"
    assert cand.evidence["basis"] == "SUPPLIER"
    assert cand.recommended_action == "HoldInvoice"
    assert cand.recommended_target == "inv.bpi.R3-A2.1"


def test_rank_puts_the_earliest_partner_first(ctx: RunContext) -> None:
    early = SPEC.to_candidate(_pair(a_id="inv.bpi.A.1", a_posted_at=A_AT), ctx)
    late = SPEC.to_candidate(
        _pair(a_id="inv.bpi.A.2", a_posted_at=datetime(2018, 5, 3, tzinfo=UTC)), ctx
    )
    assert early.rank < late.rank


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_pair(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)
