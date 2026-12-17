"""Task 3.9, generator B4 (spec §2.4, §2.7): payment terms and due dates (pure core)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from ct_loader.synth.terms import NAME, TERMS_DAYS, VERSION, WEIGHTS, due_date, terms_for

SEED = "test-seed-b4"
EXPECTED = {"NET30": 0.50, "NET45": 0.20, "NET60": 0.15, "NET14": 0.10, "NET90": 0.05}


def test_name_version_and_days() -> None:
    assert NAME == "terms"
    assert VERSION == "1"
    assert TERMS_DAYS == {"NET14": 14, "NET30": 30, "NET45": 45, "NET60": 60, "NET90": 90}


def test_weights_sum_to_exactly_one() -> None:
    assert sum(weight for _, weight in WEIGHTS) == 1


def test_shares_are_within_two_points_over_10000_suppliers() -> None:
    counts = Counter(terms_for(SEED, f"sup.bpi.{i:05d}") for i in range(10_000))
    for terms, share in EXPECTED.items():
        assert abs(counts[terms] / 10_000 - share) <= 0.02, terms


def test_terms_are_a_function_of_seed_and_supplier() -> None:
    assert terms_for(SEED, "sup.bpi.A") == terms_for(SEED, "sup.bpi.A")
    changed = sum(
        terms_for(SEED, f"sup.bpi.{i}") != terms_for("another-seed", f"sup.bpi.{i}")
        for i in range(500)
    )
    assert changed > 0


def test_due_date_is_posting_date_plus_terms_days() -> None:
    posted = datetime(2019, 3, 1, 9, 30, tzinfo=UTC)
    for terms, days in TERMS_DAYS.items():
        assert due_date(posted, terms) == date(2019, 3, 1) + timedelta(days=days)


def test_due_date_uses_the_utc_date_of_the_posting() -> None:
    late_in_utc_day = datetime(2019, 3, 1, 23, 30, tzinfo=UTC)
    early_next_day_local = datetime(2019, 3, 2, 1, 30, tzinfo=timezone(timedelta(hours=2)))
    assert due_date(late_in_utc_day, "NET30") == date(2019, 3, 31)
    assert due_date(early_next_day_local, "NET30") == date(2019, 3, 31)


def test_due_date_refuses_unknown_terms() -> None:
    with pytest.raises(KeyError):
        due_date(datetime(2019, 3, 1, tzinfo=UTC), "NET7")
