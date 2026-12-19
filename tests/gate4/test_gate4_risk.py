"""Gate 4, G4.12: the supplier risk scorecard (PHASE_4_PLAN sections 3.12 and 9.1; task 4.21).

Every supplier has a snapshot at `end`; the contributions sum to the score; ont.supplier.risk_score
is the snapshot score; scores are 0 to 100 and the bands follow the thresholds of logic.json.
The weights are the plan's (section 4, logic.json: they sum to 100). Read only.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from gate4.gate4_support import (
    CONFIG_DIR,
    END_OF_TIME,
    Conn,
    dict_rows,
    load_json,
    require_end_run,
    require_table,
    rows,
)


@pytest.fixture
def risk(owner: Conn) -> Conn:
    require_table(owner, "feat.supplier_risk", "make db-migrate")
    require_end_run(owner)
    return owner


def _config() -> dict[str, Any]:
    found: dict[str, Any] = load_json(CONFIG_DIR / "logic.json")["risk"]
    return found


def _snapshots(conn: Conn) -> list[dict[str, Any]]:
    return dict_rows(
        conn,
        "SELECT supplier_id, score, band, contributions FROM feat.supplier_risk "
        "WHERE as_of = %s ORDER BY supplier_id",
        (END_OF_TIME,),
    )


def test_g4_12_the_weights_are_the_plan_weights_and_sum_to_100() -> None:
    """G4.12 (config): the 13 factor weights sum to exactly 100 (ConfigError otherwise, 4.3)."""
    weights = _config()["weights"]
    assert len(weights) == 13
    assert sum(int(value) for value in weights.values()) == 100


def test_g4_12_every_supplier_has_a_snapshot_at_end(risk: Conn) -> None:
    """G4.12 passes when: "Every supplier has a snapshot at end" (feat.supplier_risk at END)."""
    suppliers = {row[0] for row in rows(risk, "SELECT id FROM ont.supplier")}
    if not suppliers:
        pytest.skip("ont.supplier is empty: run make sim, make build-ont, then make gate4")
    snapshotted = {row["supplier_id"] for row in _snapshots(risk)}
    missing = suppliers - snapshotted
    assert missing == set(), f"{len(missing)} suppliers have no snapshot at end"


def test_g4_12_contributions_sum_to_the_score_and_name_every_factor(risk: Conn) -> None:
    """G4.12 passes when: "contributions sum to the score" and each snapshot has the 13 factors."""
    factors = set(_config()["weights"])
    snapshots = _snapshots(risk)
    if not snapshots:
        pytest.skip("no supplier snapshot at end is recorded: run make gate4")
    unsummed = []
    unnamed = []
    for row in snapshots:
        contributions = {name: Decimal(str(value)) for name, value in row["contributions"].items()}
        if sum(contributions.values(), Decimal(0)) != Decimal(str(row["score"])):
            unsummed.append(row["supplier_id"])
        if set(contributions) != factors:
            unnamed.append(row["supplier_id"])
    assert unsummed == [], f"{len(unsummed)} snapshots do not sum to their score"
    assert unnamed == [], f"{len(unnamed)} snapshots do not carry the 13 factors"


def test_g4_12_scores_are_between_0_and_100_and_bands_follow_the_thresholds(risk: Conn) -> None:
    """G4.12 passes when: every score is in 0 to 100 and each band matches the thresholds."""
    bands = {name: int(limit) for name, limit in _config()["bands"].items()}
    snapshots = _snapshots(risk)
    if not snapshots:
        pytest.skip("no supplier snapshot at end is recorded: run make gate4")
    out_of_range = [
        row["supplier_id"] for row in snapshots if not Decimal(0) <= Decimal(row["score"]) <= 100
    ]
    assert out_of_range == [], f"{len(out_of_range)} scores are outside 0 to 100"
    wrong_band: list[str] = []
    for row in snapshots:
        score = Decimal(str(row["score"]))
        if score >= bands["RED"]:
            expected = "RED"
        elif score >= bands["AMBER"]:
            expected = "AMBER"
        else:
            expected = "GREEN"
        if row["band"] != expected:
            wrong_band.append(row["supplier_id"])
    assert wrong_band == [], f"{len(wrong_band)} bands do not follow the thresholds"


def test_g4_12_ont_supplier_risk_score_is_the_snapshot_score(risk: Conn) -> None:
    """G4.12 passes when: "ont.supplier.risk_score = snapshot score" for every supplier."""
    pairs = rows(
        risk,
        "SELECT s.id, s.risk_score, r.score FROM ont.supplier AS s "
        "LEFT JOIN feat.supplier_risk AS r ON r.supplier_id = s.id AND r.as_of = %s "
        "ORDER BY s.id",
        (END_OF_TIME,),
    )
    if not pairs:
        pytest.skip("ont.supplier is empty: run make sim, make build-ont, then make gate4")
    mismatched = [
        supplier
        for supplier, stored, snapshot in pairs
        if snapshot is None or stored is None or Decimal(str(stored)) != Decimal(str(snapshot))
    ]
    assert mismatched == [], f"{len(mismatched)} suppliers disagree with their snapshot"
