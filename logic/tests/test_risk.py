"""The supplier risk scorecard (Phase 4, task 4.17; PHASE_4_PLAN sections 3.12, 7.1, L26).

No database: the risk arithmetic and the run() writes are checked with fake connections.

The inputs are hand-made rows shaped like risk_inputs.sql returns them. Expected values are exact:
rate factors use the prior strength k = 100 around the population rate m.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic import config, risk, risk_score
from ct_logic.config import RiskConfig
from ct_logic.types import RunContext

CFG: RiskConfig = config.load()[0].risk
FACTORS = (
    "lead_ratio",
    "late_share",
    "mismatch",
    "duplicate",
    "debit_memo",
    "price_change",
    "cancellation",
    "payment_block",
    "after_the_fact",
    "lei_status",
    "parent_foreign",
    "repex",
    "chain",
)


def row(supplier: str, **values: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "supplier_id": supplier,
        "lead_n": 0,
        "lead_ratio_median": None,
        "items": 0,
        "late_share_e": 0,
        "late_share_n": 0,
        "mismatch_e": 0,
        "mismatch_n": 0,
        "duplicate_e": 0,
        "duplicate_n": 0,
        "debit_memo_e": 0,
        "debit_memo_n": 0,
        "price_change_e": 0,
        "price_change_n": 0,
        "cancellation_e": 0,
        "cancellation_n": 0,
        "payment_block_e": 0,
        "payment_block_n": 0,
        "after_the_fact_e": 0,
        "after_the_fact_n": 0,
        "legal_entity_id": None,
        "le_status": None,
        "jurisdiction": None,
        "parent_jurisdiction": None,
        "has_parent": False,
        "reporting_exceptions": None,
        "ancestors": 0,
    }
    base.update(values)
    return base


def scored(rows: list[dict[str, Any]]) -> dict[str, risk.SupplierRisk]:
    return {result.supplier_id: result for result in risk.compute(rows, CFG)}


def test_every_factor_is_present_and_the_contributions_sum_to_the_score() -> None:
    rows = [
        row("sup.a", late_share_e=5, late_share_n=10, lead_n=12, lead_ratio_median="2.0"),
        row("sup.b", mismatch_e=2, mismatch_n=4, le_status="LAPSED", legal_entity_id="le.a"),
        row("sup.c", ancestors=3, reporting_exceptions="NATURAL_PERSONS"),
    ]
    for result in scored(rows).values():
        assert set(result.contributions) == set(FACTORS)
        assert sum(result.contributions.values(), Decimal(0)) == result.score
        assert Decimal(0) <= result.score <= Decimal(100)


def test_a_clean_supplier_scores_zero_and_is_green() -> None:
    result = scored([row("sup.clean")])["sup.clean"]
    assert result.score == Decimal("0.00")
    assert result.band == "GREEN"


def test_a_lapsed_legal_entity_contributes_six() -> None:
    rows = [row("sup.s4", le_status="LAPSED", legal_entity_id="le.syn.C")]
    assert scored(rows)["sup.s4"].contributions["lei_status"] == Decimal("6.00")


def test_an_issued_legal_entity_contributes_nothing() -> None:
    rows = [row("sup.s1", le_status="ISSUED", legal_entity_id="le.syn.A")]
    assert scored(rows)["sup.s1"].contributions["lei_status"] == Decimal("0.00")


def test_no_legal_entity_zeroes_the_ownership_factors_and_nulls_the_lei_input() -> None:
    result = scored([row("sup.sim1")])["sup.sim1"]
    for factor in ("lei_status", "parent_foreign", "repex", "chain"):
        assert result.contributions[factor] == Decimal("0.00")
    assert result.inputs["lei"] is None


def test_a_parent_in_another_jurisdiction_contributes_five() -> None:
    foreign = row("sup.f", has_parent=True, jurisdiction="NL", parent_jurisdiction="US")
    local = row("sup.l", has_parent=True, jurisdiction="NL", parent_jurisdiction="NL")
    results = scored([foreign, local])
    assert results["sup.f"].contributions["parent_foreign"] == Decimal("5.00")
    assert results["sup.l"].contributions["parent_foreign"] == Decimal("0.00")


@pytest.mark.parametrize(
    ("reporting", "expected"),
    [
        ("NATURAL_PERSONS", Decimal("5.00")),
        ("NON_PUBLIC", Decimal("5.00")),
        ("NON_PUBLIC;OTHER_REASON", Decimal("5.00")),
        ("OTHER_REASON", Decimal("2.00")),
        (None, Decimal("0.00")),
    ],
)
def test_reporting_exceptions_weigh_by_reason(reporting: str | None, expected: Decimal) -> None:
    rows = [
        row("sup.r", le_status="ISSUED", legal_entity_id="le.r", reporting_exceptions=reporting)
    ]
    assert scored(rows)["sup.r"].contributions["repex"] == expected


@pytest.mark.parametrize(
    ("ancestors", "expected"),
    [(0, Decimal("0.00")), (1, Decimal("2.00")), (2, Decimal("4.00")), (5, Decimal("4.00"))],
)
def test_the_parent_chain_depth_is_banded(ancestors: int, expected: Decimal) -> None:
    rows = [row("sup.chain", le_status="ISSUED", legal_entity_id="le.c", ancestors=ancestors)]
    assert scored(rows)["sup.chain"].contributions["chain"] == expected


def test_a_rate_factor_compares_the_supplier_with_the_population() -> None:
    # m = 5 / 20 = 0.25; alpha = 25, beta = 75; A: r = (5 + 25) / (10 + 100) = 30 / 110.
    # factor = clamp((r / m - 1) / 2) = 0.04545...; contribution = 15 x that = 0.68.
    rows = [
        row("sup.a", late_share_e=5, late_share_n=10),
        row("sup.b", late_share_e=0, late_share_n=10),
    ]
    results = scored(rows)
    assert results["sup.a"].contributions["late_share"] == Decimal("0.68")
    assert results["sup.b"].contributions["late_share"] == Decimal("0.00")
    assert results["sup.a"].inputs["late_share"]["e"] == 5
    assert results["sup.a"].inputs["late_share"]["n"] == 10
    assert results["sup.a"].inputs["late_share"]["m"] == "0.2500"
    assert results["sup.a"].inputs["late_share"]["r"] == "0.2727"


def test_a_population_without_events_scores_every_rate_factor_zero() -> None:
    rows = [row("sup.a", items=5), row("sup.b", items=7)]
    for result in scored(rows).values():
        for factor in ("late_share", "mismatch", "duplicate", "debit_memo", "after_the_fact"):
            assert result.contributions[factor] == Decimal("0.00")


def test_the_lead_ratio_shrinks_towards_one_with_prior_strength_ten() -> None:
    # (10 x 2.0 + 10 x 1) / (10 + 10) = 1.5; factor = clamp(1.5 - 1) = 0.5; weight 10 -> 5.00
    rows = [row("sup.lead", lead_n=10, lead_ratio_median="2.0")]
    assert scored(rows)["sup.lead"].contributions["lead_ratio"] == Decimal("5.00")


def test_a_supplier_without_a_lead_ratio_scores_zero_on_lead() -> None:
    rows = [row("sup.none", lead_n=0, lead_ratio_median=None)]
    assert scored(rows)["sup.none"].contributions["lead_ratio"] == Decimal("0.00")


def test_the_band_follows_the_configured_thresholds() -> None:
    bands: Mapping[str, int] = {"RED": 60, "AMBER": 30}
    assert risk_score.band(Decimal("59.99"), bands) == "AMBER"
    assert risk_score.band(Decimal("60.00"), bands) == "RED"
    assert risk_score.band(Decimal("29.99"), bands) == "GREEN"
    assert risk_score.band(Decimal("30.00"), bands) == "AMBER"


def test_the_legal_entity_and_the_lei_are_recorded_in_the_inputs() -> None:
    rows = [row("sup.s4", le_status="LAPSED", legal_entity_id="le.syn.C")]
    result = scored(rows)["sup.s4"]
    assert result.inputs["lei"] == "LAPSED"
    assert result.legal_entity_id == "le.syn.C"


def test_snapshot_json_values_are_strings_with_fixed_places() -> None:
    rows = [row("sup.a", late_share_e=5, late_share_n=10), row("sup.b", late_share_n=10)]
    result = scored(rows)["sup.a"]
    assert result.contributions["late_share"] == Decimal("0.68")
    assert all(isinstance(value, str) for value in result.contributions_json().values())
    assert result.contributions_json()["late_share"] == "0.68"


class _Cursor:
    """A dict-row cursor: fetchall answers the supplier SELECT or the input SELECT by its text."""

    def __init__(self, db: _Database) -> None:
        self._db = db
        self._sql = ""

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        self._sql = sql

    def fetchall(self) -> list[dict[str, Any]]:
        if self._sql.startswith("SELECT * FROM ont.supplier"):
            return [dict(entry) for entry in self._db.suppliers]
        return [dict(entry) for entry in self._db.inputs]


class _Result:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Database:
    """A connection double: the inputs and suppliers it reads, the stored snapshots, the writes."""

    def __init__(
        self,
        inputs: list[dict[str, Any]],
        suppliers: list[dict[str, Any]],
        stored: list[tuple[object, ...]],
    ) -> None:
        self.inputs = inputs
        self.suppliers = suppliers
        self.stored = stored
        self.writes: list[tuple[str, object]] = []

    def cursor(self, row_factory: object = None) -> _Cursor:
        return _Cursor(self)

    def execute(self, sql: str, params: object = None) -> _Result:
        if sql.startswith("SELECT supplier_id, score"):
            return _Result(self.stored)
        self.writes.append((sql, params))
        return _Result([])


def _supplier(identifier: str, score: object = None) -> dict[str, Any]:
    return {
        "id": identifier,
        "_src_system": "bpi",
        "_src_record_id": identifier,
        "_load_id": "fixture-logic",
        "_loaded_at": LOADED,
        "_ont_hash": "0" * 64,
        "org_id": "org.ct.main",
        "vendor_code": identifier.upper(),
        "name": identifier,
        "blocked_for_invoices": False,
        "contact_email": None,
        "risk_score": score,
        "legal_entity_id": None,
        "rating": None,
        "payment_terms": None,
    }


LOADED = datetime(2026, 12, 13, tzinfo=UTC)


def test_run_scores_snapshots_and_writes_only_the_changed_scores(ctx: RunContext) -> None:
    inputs = [row("sup.a", late_share_e=5, late_share_n=10), row("sup.b", late_share_n=10)]
    db = _Database(inputs, [_supplier("sup.a"), _supplier("sup.b", score=Decimal("0.00"))], [])
    counts = risk.run(db, ctx, config.load()[0], loaded_at=LOADED)  # type: ignore[arg-type]
    assert counts == {"suppliers": 2, "snapshots_written": 2, "suppliers_changed": 1}
    snapshot_writes = [params for sql, params in db.writes if "feat.supplier_risk" in sql]
    assert len(snapshot_writes) == 2
    score_writes = [sql for sql, _ in db.writes if sql.startswith("UPDATE ont.supplier")]
    assert len(score_writes) == 1


def test_run_writes_nothing_when_the_stored_snapshots_and_scores_are_current(
    ctx: RunContext,
) -> None:
    cfg = config.load()[0]
    inputs = [row("sup.a", late_share_e=5, late_share_n=10), row("sup.b", late_share_n=10)]
    current = risk.compute(inputs, cfg.risk)
    stored = [
        (
            item.supplier_id,
            item.score,
            item.band,
            item.contributions_json(),
            dict(item.inputs),
            cfg.risk.version,
        )
        for item in current
    ]
    suppliers = [_supplier(item.supplier_id, score=item.score) for item in current]
    db = _Database(inputs, suppliers, stored)
    counts = risk.run(db, ctx, cfg, loaded_at=LOADED)  # type: ignore[arg-type]
    assert counts == {"suppliers": 2, "snapshots_written": 0, "suppliers_changed": 0}
    assert db.writes == []


def test_a_changed_score_gets_a_new_ont_hash(ctx: RunContext) -> None:
    inputs = [row("sup.a", late_share_e=5, late_share_n=10), row("sup.b", late_share_n=10)]
    db = _Database(inputs, [_supplier("sup.a"), _supplier("sup.b")], [])
    risk.run(db, ctx, config.load()[0], loaded_at=LOADED)  # type: ignore[arg-type]
    updates = [params for sql, params in db.writes if sql.startswith("UPDATE ont.supplier")]
    hashes = {params[4]: params[1] for params in updates}  # type: ignore[index]
    assert set(hashes) == {"sup.a", "sup.b"}
    assert all(len(str(value)) == 64 for value in hashes.values())
    assert hashes["sup.a"] != "0" * 64
