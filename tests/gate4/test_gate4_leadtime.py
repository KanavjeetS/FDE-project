"""Gate 4, G4.11: the lead-time model report (PHASE_4_PLAN sections 3.13 and 9.1; task 4.21).

Report: data/work/models/leadtime-report.json, written by `make leadtime`. Section 3.13 defines the
metrics as mean pinball losses at 0.5 and 0.9 against the baselines, the P90 coverage and the top
10 % precision; section 9.1 says "MAE" in the same place. The suite follows section 3.13 (the
detailed rule), because the model code reports pinball losses; the MAE wording is noted in the
task report. Predictions are written only when the model shipped. Read only.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from gate4.gate4_support import (
    MODELS_WORK,
    Conn,
    load_json,
    one,
    require_file,
    require_table,
)

MAKE_LEADTIME: str = "make leadtime"
REPORT: str = "leadtime-report.json"
METRICS: tuple[str, ...] = (
    "pinball50",
    "pinball90",
    "base_pinball50",
    "base_pinball90",
    "p90_coverage",
    "top10_precision",
)
MODEL_FILES: tuple[str, ...] = ("p50.txt", "p90.txt", "report.json", "SHA256SUMS")
# Section 3.13 split: the test window starts no earlier than 2018-09-01 and the embargo.
FIRST_TEST_DAY: date = date(2018, 9, 1)


@pytest.fixture
def report() -> dict[str, Any]:
    found: dict[str, Any] = load_json(require_file(MODELS_WORK / REPORT, MAKE_LEADTIME))
    return found


def test_g4_11_report_has_the_metrics_of_section_3_13(report: dict[str, Any]) -> None:
    """G4.11 passes when: the report carries the section 3.13 metrics and the ship decision."""
    assert set(METRICS) <= set(report["metrics"])
    assert isinstance(report["shipped"], bool)


def test_g4_11_shipped_only_when_both_losses_beat_the_baseline(report: dict[str, Any]) -> None:
    """G4.11 passes when: shipped = pinball50 < base50 AND pinball90 < base90 (section 3.13)."""
    metrics = {name: Decimal(str(report["metrics"][name])) for name in METRICS[:4]}
    beats = (
        metrics["pinball50"] < metrics["base_pinball50"]
        and metrics["pinball90"] < metrics["base_pinball90"]
    )
    assert report["shipped"] is beats


def test_g4_11_p90_coverage_is_a_fraction(report: dict[str, Any]) -> None:
    """G4.11 passes when: the P90 coverage is a share between 0 and 1."""
    coverage = Decimal(str(report["metrics"]["p90_coverage"]))
    assert Decimal(0) <= coverage <= Decimal(1)


def test_g4_11_test_window_starts_after_the_train_window_and_embargo(
    report: dict[str, Any],
) -> None:
    """G4.11 passes when: the test window starts at or after max(2018-09-01, train end + E days)
    (section 3.13: the embargo is the ceiling of the train P90)."""
    split = report["split"]
    train_end = date.fromisoformat(str(split["train_to"]))
    embargo = int(split["embargo_days"])
    earliest = max(FIRST_TEST_DAY, train_end + timedelta(days=embargo))
    assert date.fromisoformat(str(split["test_from"])) >= earliest


def test_g4_11_predictions_are_written_only_if_the_model_shipped(
    owner: Conn, report: dict[str, Any]
) -> None:
    """G4.11 passes when: feat.lead_time_pred is empty unless the model shipped (3.13)."""
    require_table(owner, "feat.lead_time_pred", "make db-migrate")
    predictions = one(owner, "SELECT count(*) FROM feat.lead_time_pred")
    if report["shipped"]:
        assert predictions > 0, "the model shipped but no open item has a prediction"
    else:
        assert predictions == 0, f"the model did not ship but {predictions} predictions exist"


def test_g4_11_a_shipped_model_has_its_model_files(report: dict[str, Any]) -> None:
    """G4.11 passes when: a shipped model has leadtime-<version>/ with its four files (3.13)."""
    if not report["shipped"]:
        pytest.skip("the model did not ship: no model files are expected (section 3.13)")
    folder = MODELS_WORK / f"leadtime-{report['version']}"
    for name in MODEL_FILES:
        require_file(folder / name, MAKE_LEADTIME)


def test_g4_11_the_report_names_the_version_and_the_seed(report: dict[str, Any]) -> None:
    """G4.11 passes when: the report records the config version and the training seed (3.13)."""
    assert str(report["version"]) != ""
    assert int(report["seed"]) == 20261213
