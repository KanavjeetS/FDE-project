"""Supplier risk scorecard (Phase 4, task 4.17; PHASE_4_PLAN sections 3.12, 6.1, L26).

risk_inputs.sql returns one row per supplier with the raw counts visible at the clock. compute() is
pure: it turns those rows into the 13 factor scores (rate factors smoothed around the population
rate with prior strength k, the lead factor around 1, and the binary and banded ownership factors),
the contributions (weight x score, half-up to two places) and the band. run() reads the inputs,
snapshots the scores in feat.supplier_risk for the clock (an unchanged row is not rewritten), and
writes ont.supplier.risk_score with its _ont_hash only where the score changed.

The inputs JSON maps each factor to its detail; "lei" holds the legal entity status, or null when
the supplier has no legal entity (its ownership factors are then 0). run() does not commit; the
caller owns the transaction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ct_loader.upsert import hash_row
from ct_logic import risk_score
from ct_logic.config import LogicConfig, RiskConfig
from ct_logic.paths import read_sql
from ct_logic.types import RunContext

Conn = psycopg.Connection[Any]

# (factor, events column, opportunities column) of the rate factors (3.12).
RATE_FACTORS: Final[tuple[tuple[str, str, str], ...]] = (
    ("late_share", "late_share_e", "late_share_n"),
    ("mismatch", "mismatch_e", "mismatch_n"),
    ("duplicate", "duplicate_e", "duplicate_n"),
    ("debit_memo", "debit_memo_e", "debit_memo_n"),
    ("price_change", "price_change_e", "price_change_n"),
    ("cancellation", "cancellation_e", "cancellation_n"),
    ("payment_block", "payment_block_e", "payment_block_n"),
    ("after_the_fact", "after_the_fact_e", "after_the_fact_n"),
)
LEI_BAD: Final = frozenset({"LAPSED", "RETIRED", "ANNULLED"})
REPEX_FULL: Final = frozenset({"NATURAL_PERSONS", "NON_PUBLIC"})
REPEX_OTHER: Final = Decimal("0.4")
_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_HALF: Final = Decimal("0.5")
_LEAD_ROUND: Final = 6
_PLACES: Final = 4

_SNAPSHOT_SQL: Final = (
    "INSERT INTO feat.supplier_risk (as_of, supplier_id, run_id, version, score, band, "
    "contributions, inputs) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (as_of, supplier_id) DO UPDATE SET run_id = EXCLUDED.run_id, "
    "version = EXCLUDED.version, score = EXCLUDED.score, band = EXCLUDED.band, "
    "contributions = EXCLUDED.contributions, inputs = EXCLUDED.inputs"
)
_STORED_SQL: Final = (
    "SELECT supplier_id, score, band, contributions, inputs, version "
    "FROM feat.supplier_risk WHERE as_of = %s"
)
_SUPPLIERS_SQL: Final = 'SELECT * FROM ont.supplier ORDER BY id COLLATE "C"'
_SET_SCORE_SQL: Final = (
    "UPDATE ont.supplier SET risk_score = %s, _ont_hash = %s, _load_id = %s, _loaded_at = %s "
    "WHERE id = %s"
)


@dataclass(frozen=True)
class SupplierRisk:
    """One supplier's scorecard at the clock."""

    supplier_id: str
    legal_entity_id: str | None
    score: Decimal
    band: str
    contributions: Mapping[str, Decimal]
    inputs: Mapping[str, Any]

    def contributions_json(self) -> dict[str, str]:
        return {factor: f"{value:.2f}" for factor, value in self.contributions.items()}


def _fmt(value: Decimal) -> str:
    return f"{value:.{_PLACES}f}"


def _rate_factors(
    rows: Sequence[Mapping[str, Any]], prior_strength: int
) -> dict[str, dict[str, tuple[Decimal, dict[str, Any]]]]:
    """Per supplier, per rate factor: the factor score and its detail (e, n, m, r, score)."""
    out: dict[str, dict[str, tuple[Decimal, dict[str, Any]]]] = {
        str(row["supplier_id"]): {} for row in rows
    }
    for factor, events_column, opportunities_column in RATE_FACTORS:
        total_events = sum(int(row[events_column]) for row in rows)
        total_opportunities = sum(int(row[opportunities_column]) for row in rows)
        rate = (
            Decimal(total_events) / Decimal(total_opportunities) if total_opportunities else _ZERO
        )
        for row in rows:
            events = int(row[events_column])
            opportunities = int(row[opportunities_column])
            smoothed = risk_score.smoothed_rate(events, opportunities, rate, prior_strength)
            score = risk_score.rate_factor(smoothed, rate)
            detail = {
                "e": events,
                "n": opportunities,
                "m": _fmt(rate),
                "r": _fmt(smoothed),
                "score": _fmt(score),
            }
            out[str(row["supplier_id"])][factor] = (score, detail)
    return out


def _lead(row: Mapping[str, Any], prior_strength: int) -> tuple[Decimal, dict[str, Any]]:
    count = int(row["lead_n"])
    raw = row["lead_ratio_median"]
    ratio = None if raw is None else Decimal(f"{float(raw):.{_LEAD_ROUND}f}")
    score = risk_score.lead_factor(ratio, count, prior_strength)
    detail = {
        "n": count,
        "ratio": None if ratio is None else _fmt(ratio),
        "score": _fmt(score),
    }
    return score, detail


def _repex(reporting: object) -> Decimal:
    if not reporting:
        return _ZERO
    reasons = {part.strip() for part in str(reporting).split(";") if part.strip()}
    if reasons & REPEX_FULL:
        return _ONE
    return REPEX_OTHER if reasons else _ZERO


def _chain(ancestors: int) -> Decimal:
    if ancestors >= 2:
        return _ONE
    return _HALF if ancestors == 1 else _ZERO


def compute(rows: Sequence[Mapping[str, Any]], cfg: RiskConfig) -> list[SupplierRisk]:
    """The scorecard of every supplier row, ordered by supplier id. Pure: no database."""
    ordered = sorted(rows, key=lambda row: str(row["supplier_id"]))
    rate = _rate_factors(ordered, cfg.prior_strength)
    results: list[SupplierRisk] = []
    for row in ordered:
        supplier = str(row["supplier_id"])
        factors: dict[str, Decimal] = {}
        detail: dict[str, Any] = {}
        for factor, (score, values) in rate[supplier].items():
            factors[factor] = score
            detail[factor] = values
        lead_score, lead_detail = _lead(row, cfg.lead_prior_strength)
        factors["lead_ratio"] = lead_score
        detail["lead_ratio"] = lead_detail

        status = row["le_status"]
        has_entity = row["legal_entity_id"] is not None
        lei_score = _ONE if status in LEI_BAD else _ZERO
        foreign = bool(row["has_parent"]) and row["parent_jurisdiction"] != row["jurisdiction"]
        factors["lei_status"] = lei_score
        factors["parent_foreign"] = _ONE if foreign else _ZERO
        factors["repex"] = _repex(row["reporting_exceptions"])
        factors["chain"] = _chain(int(row["ancestors"]))
        detail["lei"] = status if has_entity else None

        total, contributions = risk_score.score(factors, cfg.weights)
        results.append(
            SupplierRisk(
                supplier_id=supplier,
                legal_entity_id=None
                if row["legal_entity_id"] is None
                else str(row["legal_entity_id"]),
                score=total,
                band=risk_score.band(total, cfg.bands),
                contributions=contributions,
                inputs=detail,
            )
        )
    return results


def _params(ctx: RunContext) -> dict[str, object]:
    activities = ctx.activities
    return {
        "as_of": ctx.as_of,
        "act_debit_memo": list(activities["debit_memo"]),
        "act_price_change": list(activities["price_change"]),
        "act_cancel": list(activities["cancel"]),
        "act_payment_block": list(activities["payment_block"]),
    }


def _fetch(conn: Conn, ctx: RunContext) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(read_sql("risk_inputs.sql"), _params(ctx))
        return list(cursor.fetchall())


def _snapshot(conn: Conn, scored: Sequence[SupplierRisk], ctx: RunContext, version: str) -> int:
    """Write the snapshots that differ from the stored row of this clock. Returns rows written."""
    stored: dict[str, tuple[object, ...]] = {
        str(row[0]): (Decimal(str(row[1])), row[2], row[3], row[4], row[5])
        for row in conn.execute(_STORED_SQL, (ctx.as_of,)).fetchall()
    }
    written = 0
    for result in scored:
        current = (
            result.score,
            result.band,
            result.contributions_json(),
            dict(result.inputs),
            version,
        )
        if stored.get(result.supplier_id) == current:
            continue
        conn.execute(
            _SNAPSHOT_SQL,
            (
                ctx.as_of,
                result.supplier_id,
                ctx.run_id,
                version,
                result.score,
                result.band,
                Jsonb(result.contributions_json()),
                Jsonb(dict(result.inputs)),
            ),
        )
        written += 1
    return written


def _score_suppliers(
    conn: Conn, scored: Sequence[SupplierRisk], ctx: RunContext, loaded_at: datetime
) -> int:
    """Write ont.supplier.risk_score and its _ont_hash where the score changed. Returns rows."""
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(_SUPPLIERS_SQL)
        suppliers: dict[str, dict[str, Any]] = {
            str(row["id"]): dict(row) for row in cursor.fetchall()
        }
    changed = 0
    for result in scored:
        row = suppliers.get(result.supplier_id)
        if row is None or row["risk_score"] == result.score:
            continue
        row["risk_score"] = result.score
        row["_load_id"] = ctx.run_id
        row["_loaded_at"] = loaded_at
        ont_hash = hash_row("Supplier", row)
        conn.execute(
            _SET_SCORE_SQL,
            (result.score, ont_hash, ctx.run_id, loaded_at, result.supplier_id),
        )
        changed += 1
    return changed


def run(conn: Conn, ctx: RunContext, cfg: LogicConfig, *, loaded_at: datetime) -> dict[str, int]:
    """Score every supplier at ctx.as_of. Counts: suppliers, snapshots written, scores changed."""
    scored = compute(_fetch(conn, ctx), cfg.risk)
    snapshots = _snapshot(conn, scored, ctx, cfg.risk.version)
    changed = _score_suppliers(conn, scored, ctx, loaded_at)
    return {"suppliers": len(scored), "snapshots_written": snapshots, "suppliers_changed": changed}


__all__ = ["RATE_FACTORS", "SupplierRisk", "compute", "run"]
