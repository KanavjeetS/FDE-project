"""Task 3.9, generator B2 (spec §2.4, §2.7): promised dates (pure core, no database)."""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from decimal import Decimal

from ct_loader.synth.common import draw
from ct_loader.synth.promised import (
    NAME,
    VERSION,
    Calibration,
    promised,
    promised_days,
    round_tenth,
)

SEED = "test-seed-b2"
BASE = date(2019, 3, 1)


def test_name_and_version() -> None:
    assert NAME == "promised"
    assert VERSION == "1"


def test_promised_is_at_least_one_day_after_base() -> None:
    for i in range(10_000):
        due = promised(BASE, 0.1, draw(SEED, NAME, VERSION, str(i)))
        assert due >= BASE + timedelta(days=1)
    assert promised(BASE, 0.1, 0.5) == BASE + timedelta(days=1)


def test_draw_of_one_half_gives_the_median() -> None:
    assert promised_days(40.0, 0.5) == 40
    assert promised(BASE, 40.0, 0.5) == BASE + timedelta(days=40)


def test_median_of_10000_draws_is_within_five_percent() -> None:
    days = [promised_days(40.0, draw(SEED, NAME, VERSION, str(i))) for i in range(10_000)]
    assert abs(statistics.median(days) - 40) <= 0.05 * 40


def test_days_grow_with_the_draw() -> None:
    values = [promised_days(40.0, step / 100) for step in range(100)]
    assert values == sorted(values)


def test_calibration_uses_the_global_median_for_small_and_null_areas() -> None:
    calibration = Calibration(
        global_median=Decimal("21.5"),
        area_medians={"IT": Decimal("12.0")},
    )
    assert calibration.median_for("IT") == Decimal("12.0")
    assert calibration.median_for("OFFICE") == Decimal("21.5")
    assert calibration.median_for(None) == Decimal("21.5")


def test_round_tenth_rounds_half_up() -> None:
    assert round_tenth(12.25) == Decimal("12.3")
    assert round_tenth(12.0) == Decimal("12.0")
    assert round_tenth(7.5) == Decimal("7.5")


def test_same_inputs_same_date() -> None:
    assert promised(BASE, 25.0, 0.37) == promised(BASE, 25.0, 0.37)
