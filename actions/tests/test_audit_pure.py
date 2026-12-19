"""Pure part of the audit writer: canonical JSON, chain hash, verification (PHASE_5_PLAN A3)."""

import copy
import hashlib
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from ct_actions.audit import canonical_json, chain_hash, verify

# --- canonical JSON ---------------------------------------------------------------------------


def test_keys_are_sorted_and_separators_are_compact() -> None:
    assert canonical_json({"b": 1, "a": "x"}) == '{"a":"x","b":1}'


def test_insertion_order_does_not_change_the_bytes() -> None:
    first = canonical_json({"action_id": "7f3c", "total": Decimal("10.5")})
    second = canonical_json({"total": Decimal("10.5"), "action_id": "7f3c"})
    assert first == second


def test_non_ascii_text_is_kept_as_is() -> None:
    assert canonical_json({"name": "Zoë"}) == '{"name":"Zoë"}'


def test_decimal_is_a_two_place_money_string_rounded_half_up() -> None:
    assert canonical_json({"x": Decimal("12.5")}) == '{"x":"12.50"}'
    assert canonical_json({"x": Decimal("0.005")}) == '{"x":"0.01"}'
    assert canonical_json({"x": Decimal("-2.345")}) == '{"x":"-2.35"}'


def test_aware_datetime_is_utc_with_z_suffix_to_the_second() -> None:
    cet = timezone(timedelta(hours=1))
    ts = datetime(2026, 12, 19, 10, 30, 5, 999999, tzinfo=cet)
    assert canonical_json({"ts": ts}) == '{"ts":"2026-12-19T09:30:05Z"}'


def test_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        canonical_json({"ts": datetime(2026, 1, 1, 0, 0)})


def test_date_becomes_iso_date() -> None:
    assert canonical_json({"d": date(2026, 12, 19)}) == '{"d":"2026-12-19"}'


def test_none_bool_and_int_keep_their_json_types() -> None:
    assert canonical_json({"n": None, "t": True, "f": False, "i": 3}) == (
        '{"f":false,"i":3,"n":null,"t":true}'
    )


def test_lists_and_tuples_keep_order() -> None:
    assert canonical_json({"xs": [3, 1, 2]}) == '{"xs":[3,1,2]}'
    assert canonical_json({"xs": (3, 1)}) == '{"xs":[3,1]}'


def test_nested_mappings_are_canonical_too() -> None:
    assert canonical_json({"o": {"z": 1, "a": {"y": None}}}) == '{"o":{"a":{"y":null},"z":1}}'


def test_float_is_refused_because_it_drifts() -> None:
    with pytest.raises(TypeError, match="float"):
        canonical_json({"total": 10.5})


def test_unknown_type_is_refused() -> None:
    with pytest.raises(TypeError):
        canonical_json({"x": object()})


def test_non_string_key_is_refused() -> None:
    with pytest.raises(TypeError):
        canonical_json({1: "x"})


def test_input_is_not_mutated() -> None:
    row: dict[str, Any] = {"b": Decimal("1"), "a": [1, 2]}
    before = copy.deepcopy(row)
    canonical_json(row)
    assert row == before


# --- chain hash -------------------------------------------------------------------------------


def _expected(prev: str, body: str) -> str:
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


def test_chain_hash_is_sha256_of_prev_then_canonical_json() -> None:
    row = {"action_id": "7f3c", "type": "hold_invoice"}
    expected = _expected("", canonical_json(row))
    assert chain_hash(None, row) == expected
    assert len(expected) == 64


def test_empty_string_and_none_as_previous_hash_are_the_same_genesis() -> None:
    row = {"seq": 1}
    assert chain_hash(None, row) == chain_hash("", row)


def test_previous_hash_is_part_of_the_input() -> None:
    row = {"seq": 2}
    prev = "a" * 64
    assert chain_hash(prev, row) == _expected(prev, canonical_json(row))
    assert chain_hash(prev, row) != chain_hash("b" * 64, row)


def test_any_change_in_the_row_changes_the_hash() -> None:
    base = chain_hash("c" * 64, {"amount": Decimal("100.00"), "state": "EXECUTED"})
    assert base != chain_hash("c" * 64, {"amount": Decimal("100.01"), "state": "EXECUTED"})
    assert base != chain_hash("c" * 64, {"amount": Decimal("100.00"), "state": "UNDONE"})


def test_chain_hash_is_deterministic() -> None:
    row = {"a": 1, "b": [Decimal("2.5")]}
    assert chain_hash("x", row) == chain_hash("x", dict(reversed(list(row.items()))))


# --- verify ------------------------------------------------------------------------------------


def _chain(bodies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev: str | None = None
    for body in bodies:
        row = {**body, "hash_prev": prev}
        row["hash"] = chain_hash(prev, row)
        rows.append(row)
        prev = str(row["hash"])
    return rows


BODIES: list[dict[str, Any]] = [
    {"seq": 1, "action_id": "a1", "type": "hold_invoice", "amount": Decimal("100.00")},
    {"seq": 2, "action_id": "a1", "type": "hold_invoice", "state": "EXECUTED"},
    {"seq": 3, "action_id": "a2", "type": "release_invoice", "amount": Decimal("100.00")},
]


def test_empty_chain_verifies() -> None:
    result = verify([])
    assert result.ok is True
    assert result.first_bad is None


def test_an_intact_chain_verifies() -> None:
    result = verify(_chain(BODIES))
    assert result.ok is True
    assert result.first_bad is None


def test_verify_does_not_mutate_the_rows() -> None:
    rows = _chain(BODIES)
    before = copy.deepcopy(rows)
    verify(rows)
    assert rows == before


def test_a_changed_field_is_found_at_its_row() -> None:
    rows = _chain(BODIES)
    rows[1]["state"] = "UNDONE"
    result = verify(rows)
    assert result.ok is False
    assert result.first_bad == 1


def test_a_changed_first_row_is_found_at_index_zero() -> None:
    rows = _chain(BODIES)
    rows[0]["amount"] = Decimal("999.00")
    assert verify(rows).first_bad == 0


def test_a_recomputed_hash_breaks_the_next_link() -> None:
    rows = _chain(BODIES)
    rows[1]["state"] = "UNDONE"
    body = {k: v for k, v in rows[1].items() if k != "hash"}
    rows[1]["hash"] = chain_hash(str(rows[0]["hash"]), body)
    result = verify(rows)
    assert result.ok is False
    assert result.first_bad == 2


def test_a_deleted_middle_row_is_detected() -> None:
    rows = _chain(BODIES)
    del rows[1]
    assert verify(rows).first_bad == 1


def test_reordered_rows_are_detected() -> None:
    rows = _chain(BODIES)
    rows[1], rows[2] = rows[2], rows[1]
    assert verify(rows).ok is False


def test_first_row_with_a_previous_hash_is_refused() -> None:
    rows = _chain(BODIES)
    rows[0]["hash_prev"] = "d" * 64
    rows[0]["hash"] = chain_hash("d" * 64, {k: v for k, v in rows[0].items() if k != "hash"})
    assert verify(rows).first_bad == 0


def test_missing_hash_is_a_fault_not_a_crash() -> None:
    rows = _chain(BODIES)
    del rows[2]["hash"]
    assert verify(rows).first_bad == 2


def test_missing_hash_prev_is_a_fault_not_a_crash() -> None:
    rows = _chain(BODIES)
    del rows[1]["hash_prev"]
    assert verify(rows).first_bad == 1


def test_a_float_in_a_row_is_a_fault_not_a_crash() -> None:
    rows = _chain(BODIES)
    rows[1]["amount"] = 3.5
    assert verify(rows).first_bad == 1


def test_a_truncated_tail_still_verifies_so_the_anchor_must_catch_it() -> None:
    # A prefix of a valid chain is still a valid chain; the hourly anchor (A10) detects truncation.
    rows = _chain(BODIES)
    assert verify(rows[:2]).ok is True


def test_verify_returns_the_fault_with_the_expected_row_index_for_long_chains() -> None:
    bodies = [{"seq": i} for i in range(50)]
    rows = _chain(bodies)
    rows[37]["seq"] = -1
    assert verify(rows).first_bad == 37


def test_aware_datetime_in_a_body_chains_and_verifies() -> None:
    ts = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    rows = _chain([{"seq": 1, "ts": ts}])
    assert verify(rows).ok is True
