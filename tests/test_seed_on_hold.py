"""Unit tests for the pure selection logic of scripts/seed_on_hold.py (no ERPNext, no database).

The live hold goes through the action service and is checked by the seed's own verification and
by the Gate 5 suite; these tests pin the rules that choose the invoices: the eligibility limits,
one invoice per supplier, the preference order, the exclusions and the idempotent record reading.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from seed_on_hold import (
    CAP_EUR,
    GATE5_TARGETS,
    REASON,
    Candidate,
    candidate_of,
    eligible,
    excluded_names,
    plan_lines,
    preferred_suppliers,
    record_hold,
    select,
    still_held,
)

NONE: frozenset[str] = frozenset()


def _cand(
    name: str,
    supplier: str,
    total: str = "1000",
    outstanding: str | None = None,
    *,
    docstatus: int = 1,
    is_return: int = 0,
    on_hold: int = 0,
) -> Candidate:
    return Candidate(
        name=name,
        supplier=supplier,
        grand_total=Decimal(total),
        outstanding=Decimal(total if outstanding is None else outstanding),
        docstatus=docstatus,
        is_return=is_return,
        on_hold=on_hold,
    )


def test_cap_is_ten_thousand_eur() -> None:
    assert Decimal("10000") == CAP_EUR


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        (_cand("A-1", "s1", "10000"), True),
        (_cand("A-2", "s1", "10000.01"), False),
        (_cand("A-3", "s1", "0"), False),
        (_cand("A-4", "s1", "-5"), False),
        (_cand("A-5", "s1", "500", docstatus=0), False),
        (_cand("A-6", "s1", "500", is_return=1), False),
        (_cand("A-7", "s1", "500", on_hold=1), False),
        (_cand("A-8", "s1", "500", outstanding="0"), False),
        (_cand("", "s1", "500"), False),
    ],
)
def test_eligible_applies_each_limit(candidate: Candidate, expected: bool) -> None:
    assert eligible(candidate, excluded=NONE) is expected


def test_eligible_refuses_excluded_names() -> None:
    assert not eligible(
        _cand("ACC-PINV-2026-00765", "s1"), excluded=frozenset({"ACC-PINV-2026-00765"})
    )


def test_preferred_suppliers_keep_first_appearance_without_duplicates() -> None:
    text = (
        '{"question": "for vendorID_0457?"}\n'
        '{"question": "for vendorID_0614 and vendorID_0457 again"}\n'
        '{"question": "vendorID_1107"}\n'
    )
    assert preferred_suppliers(text) == ["vendorID_0457", "vendorID_0614", "vendorID_1107"]
    assert preferred_suppliers("no codes here") == []


def test_select_takes_one_invoice_per_supplier_with_the_lowest_name() -> None:
    pool = [
        _cand("ACC-PINV-2", "s1"),
        _cand("ACC-PINV-1", "s1"),
        _cand("ACC-PINV-3", "s2"),
    ]
    chosen = select(pool, count=5, excluded=NONE)
    assert [(c.name, c.supplier) for c in chosen] == [("ACC-PINV-1", "s1"), ("ACC-PINV-3", "s2")]


def test_select_puts_preferred_suppliers_first_in_their_order() -> None:
    pool = [
        _cand("ACC-PINV-1", "vendorID_0001"),
        _cand("ACC-PINV-2", "vendorID_0900"),
        _cand("ACC-PINV-3", "vendorID_0500"),
    ]
    chosen = select(
        pool, count=3, excluded=NONE, preferred=["vendorID_0500", "vendorID_0900", "vendorID_0777"]
    )
    assert [c.supplier for c in chosen] == ["vendorID_0500", "vendorID_0900", "vendorID_0001"]


def test_select_respects_count_and_zero_count() -> None:
    pool = [_cand(f"ACC-PINV-{i}", f"s{i}") for i in range(1, 8)]
    assert len(select(pool, count=5, excluded=NONE)) == 5
    assert select(pool, count=0, excluded=NONE) == []
    assert select(pool, count=-1, excluded=NONE) == []


def test_select_returns_fewer_when_suppliers_run_out() -> None:
    pool = [_cand("ACC-PINV-1", "s1"), _cand("ACC-PINV-2", "s1")]
    assert len(select(pool, count=5, excluded=NONE)) == 1


def test_select_skips_covered_suppliers_and_excluded_invoices() -> None:
    pool = [
        _cand("ACC-PINV-1", "s1"),
        _cand("ACC-PINV-2", "s2"),
        _cand("ACC-PINV-3", "s3"),
    ]
    chosen = select(
        pool,
        count=5,
        excluded=frozenset({"ACC-PINV-2"}),
        covered=frozenset({"s1"}),
    )
    assert [c.name for c in chosen] == ["ACC-PINV-3"]


def test_select_is_independent_of_input_order() -> None:
    pool = [_cand(f"ACC-PINV-{i}", f"s{i % 3}") for i in range(1, 10)]
    forward = select(pool, count=3, excluded=NONE)
    backward = select(list(reversed(pool)), count=3, excluded=NONE)
    assert forward == backward


def test_select_never_picks_an_ineligible_invoice() -> None:
    pool = [
        _cand("ACC-PINV-1", "s1", "12000"),
        _cand("ACC-PINV-2", "s1", "9000", on_hold=1),
        _cand("ACC-PINV-3", "s1", "9000"),
    ]
    chosen = select(pool, count=5, excluded=NONE)
    assert [c.name for c in chosen] == ["ACC-PINV-3"]


def test_both_gate_targets_are_excluded_even_without_the_target_file() -> None:
    assert frozenset({"ACC-PINV-2026-00765", "ACC-PINV-2026-00766"}) == GATE5_TARGETS
    assert excluded_names(None, []) == GATE5_TARGETS
    assert not eligible(_cand("ACC-PINV-2026-00765", "s1"), excluded=excluded_names(None, []))
    assert not eligible(_cand("ACC-PINV-2026-00766", "s1"), excluded=excluded_names(None, []))


def test_the_gate6_target_file_adds_to_the_gate_targets_and_the_record_is_excluded() -> None:
    names = excluded_names({"erp_name": "ACC-PINV-2026-00999"}, ["ACC-PINV-9"])
    assert names >= GATE5_TARGETS
    assert "ACC-PINV-2026-00999" in names
    assert "ACC-PINV-9" in names


def test_candidate_of_tolerates_missing_and_bad_values() -> None:
    row: dict[str, Any] = {
        "name": "ACC-PINV-1",
        "supplier": "s1",
        "grand_total": None,
        "outstanding_amount": "nan",
        "docstatus": "1",
        "is_return": None,
        "on_hold": "0",
    }
    found = candidate_of(row)
    assert found.grand_total == Decimal("0")
    assert found.outstanding == Decimal("0")
    assert (found.docstatus, found.is_return, found.on_hold) == (1, 0, 0)
    assert not eligible(found, excluded=NONE)


def test_still_held_keeps_only_invoices_held_with_this_seed_comment() -> None:
    record: dict[str, Any] = {
        "invoices": [
            {"erp_name": "ACC-PINV-1", "supplier": "s1"},
            {"erp_name": "ACC-PINV-2", "supplier": "s2"},
            {"erp_name": "ACC-PINV-3", "supplier": "s3"},
        ]
    }
    current: dict[str, dict[str, Any]] = {
        "ACC-PINV-1": {"on_hold": 1, "hold_comment": REASON},
        "ACC-PINV-2": {"on_hold": 0, "hold_comment": None},  # released since the seed
        "ACC-PINV-3": {},  # the lookup found nothing
    }
    kept = still_held(record, current)
    assert [entry["erp_name"] for entry in kept] == ["ACC-PINV-1"]


def test_plan_lines_show_kept_and_new_holds() -> None:
    picks = [_cand("ACC-PINV-7", "s7", "250")]
    lines = plan_lines(picks, [{"erp_name": "ACC-PINV-1", "supplier": "s1"}], 5)
    text = "\n".join(lines)
    assert "already held by a previous seed: 1" in text
    assert "kept    ACC-PINV-1" in text
    assert "to hold now: 1 (wanted 5)" in text
    assert "hold    ACC-PINV-7  s7" in text


def test_selection_over_a_sequence_is_a_list() -> None:
    chosen: Sequence[Candidate] = select([_cand("ACC-PINV-1", "s1")], count=1, excluded=NONE)
    assert len(chosen) == 1


def test_a_released_invoice_leaves_the_held_count_but_stays_excluded() -> None:
    record: dict[str, Any] = {
        "invoices": [
            {"erp_name": "ACC-PINV-1", "supplier": "s1"},
            {"erp_name": "ACC-PINV-2", "supplier": "s2"},
        ]
    }
    current: dict[str, dict[str, Any]] = {
        "ACC-PINV-1": {"on_hold": 0, "hold_comment": None},  # released since
        "ACC-PINV-2": {"on_hold": 1, "hold_comment": REASON},
    }
    before = [dict(entry) for entry in record["invoices"]]
    kept = still_held(record, current)
    assert [entry["erp_name"] for entry in kept] == ["ACC-PINV-2"]
    assert record["invoices"] == before, "still_held must not change the record"
    recorded = [str(entry["erp_name"]) for entry in record["invoices"]]
    assert "ACC-PINV-1" in excluded_names(None, recorded)


def test_record_hold_keeps_every_entry_including_released_ones() -> None:
    record: dict[str, Any] = {
        "invoices": [{"erp_name": "ACC-PINV-1", "supplier": "s1"}],  # released since
    }
    kept: list[dict[str, Any]] = []
    record_hold(record, kept, {"erp_name": "ACC-PINV-7", "supplier": "s7"})
    assert [entry["erp_name"] for entry in record["invoices"]] == ["ACC-PINV-1", "ACC-PINV-7"]
    assert [entry["erp_name"] for entry in kept] == ["ACC-PINV-7"]
    recorded = [str(entry["erp_name"]) for entry in record["invoices"]]
    assert {"ACC-PINV-1", "ACC-PINV-7"} <= excluded_names(None, recorded)
