"""Shared synthetic-layer helpers and the free-space guard (Phase 3, task 3.9; spec §2.3, §0.6).

Pure functions and fake cursors only. The live writes are exercised by
tests/smoke/test_synth_live.py (task C1). The disk guard is tested here because no other A1 test
file is assigned to it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from ct_loader import diskguard
from ct_loader.diskguard import GIB, DiskError, require_free
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    SEED_ENV,
    OutputHash,
    SynthError,
    apply_updates,
    bottom_k,
    draw,
    fingerprint,
    pick,
    seed_from_env,
    update_sql,
    weighted,
)

AT = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
HASH_A = "a" * 64
HASH_B = "b" * 64


class FakeCopy:
    def __init__(self, sink: list[tuple[object, ...]]) -> None:
        self._sink = sink

    def __enter__(self) -> FakeCopy:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def write_row(self, row: tuple[object, ...]) -> None:
        self._sink.append(tuple(row))


class FakeCursor:
    """Records every statement and COPY; rowcount is what the last UPDATE reports."""

    def __init__(self, rowcount: int = 0) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.copy_sql: list[str] = []
        self.copied: list[tuple[object, ...]] = []
        self.rowcount = rowcount

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        self.statements.append((sql, params))
        return self

    def copy(self, sql: str) -> FakeCopy:
        self.copy_sql.append(sql)
        return FakeCopy(self.copied)


# --- seeds and draws ----------------------------------------------------------------------------


def test_draw_matches_the_pinned_vectors() -> None:
    # Computed once from spec §0 rule 1: sha256 of "seed|generator|version|key|slot".
    assert draw("20261213", "qty_price", "1", "po.bpi.1", 0) == 0.004356792149699379
    assert draw("20261213", "qty_price", "1", "po.bpi.1", 1) == 0.5878111787577572
    assert draw("20261213", "qty_price", "2", "po.bpi.1", 0) == 0.42659255860085427


def test_draw_changes_with_slot_and_version_and_stays_in_the_unit_interval() -> None:
    base = draw("20261213", "qty_price", "1", "po.bpi.1", 0)
    assert draw("20261213", "qty_price", "1", "po.bpi.1", 1) != base
    assert draw("20261213", "qty_price", "2", "po.bpi.1", 0) != base
    assert 0.0 <= base < 1.0


def test_fingerprint_is_the_pinned_formula_and_hides_the_seed() -> None:
    assert fingerprint("20261213") == "b6c3d52619b02460"
    assert "20261213" not in fingerprint("20261213")


def test_seed_from_env_returns_the_value_when_set() -> None:
    assert seed_from_env({SEED_ENV: "20261213"}) == "20261213"


def test_seed_from_env_refuses_a_missing_or_blank_seed_without_echoing_it() -> None:
    with pytest.raises(SynthError, match="CT_SYNTH_SEED is not set") as missing:
        seed_from_env({})
    assert "CT_SYNTH_SEED" in str(missing.value)
    with pytest.raises(SynthError) as blank:
        seed_from_env({SEED_ENV: "   "})
    assert "   " not in str(blank.value)


def test_pick_returns_members_of_the_options_and_a_single_option_always() -> None:
    options = ("NET30", "NET45", "NET60")
    chosen = {pick("20261213", "terms", "1", f"sup.{i}", options) for i in range(200)}
    assert chosen <= set(options)
    assert len(chosen) == 3
    assert pick("20261213", "terms", "1", "x", ("only",)) == "only"


def test_weighted_refuses_weights_that_do_not_sum_to_exactly_one() -> None:
    with pytest.raises(ValueError, match="sum to exactly 1"):
        weighted(
            "20261213",
            "terms",
            "1",
            "sup.1",
            (("NET30", Decimal("0.50")), ("NET45", Decimal("0.40"))),
        )


def test_weighted_is_deterministic_for_a_key() -> None:
    weights = (("a", Decimal("0.5")), ("b", Decimal("0.5")))
    first = weighted("20261213", "terms", "1", "sup.9", weights)
    assert first == weighted("20261213", "terms", "1", "sup.9", weights)
    assert first in {"a", "b"}


def test_bottom_k_does_not_depend_on_input_order() -> None:
    keys = [f"sup.{i:03d}" for i in range(50)]
    forward = bottom_k("20261213", "email", "1", keys, 7)
    assert forward == bottom_k("20261213", "email", "1", list(reversed(keys)), 7)
    assert forward == bottom_k("20261213", "email", "1", keys[25:] + keys[:25], 7)
    assert len(forward) == 7


# --- output hash --------------------------------------------------------------------------------


def test_output_hash_does_not_depend_on_the_order_rows_are_added() -> None:
    rows = [("po.bpi.2", {"qty": 3}), ("po.bpi.1", {"qty": 5}), ("_params", {"seed": "fp"})]
    forward = OutputHash()
    backward = OutputHash()
    for key, values in rows:
        forward.add(key, values)
    for key, values in reversed(rows):
        backward.add(key, values)
    digest = forward.hexdigest()
    assert digest == backward.hexdigest()
    assert len(digest) == 64
    assert all(ch in "0123456789abcdef" for ch in digest)


def test_output_hash_changes_when_a_value_changes() -> None:
    first = OutputHash()
    first.add("po.bpi.1", {"qty": 5})
    second = OutputHash()
    second.add("po.bpi.1", {"qty": 6})
    assert first.hexdigest() != second.hexdigest()


# --- set-based update ---------------------------------------------------------------------------


def test_update_sql_for_a_two_column_update_is_exact() -> None:
    expected = (
        "UPDATE ont.po_item AS o SET quantity = s.quantity, unit_price_eur = s.unit_price_eur, "
        "_ont_hash = s._ont_hash, _load_id = %(load_id)s, _loaded_at = %(loaded_at)s "
        "FROM tmp_ont_po_item_upd AS s WHERE o.id = s.id AND "
        "(o.quantity, o.unit_price_eur, o._ont_hash) IS DISTINCT FROM "
        "(s.quantity, s.unit_price_eur, s._ont_hash)"
    )
    assert update_sql("ont.po_item", "tmp_ont_po_item_upd", ("quantity", "unit_price_eur")) == (
        expected
    )


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("ont.po_item; DROP TABLE ont.po_item", ("quantity",)),
        ("po_item", ("quantity",)),
        ("ont.po_item", ("Quantity",)),
        ("ont.po_item", ("quantity); DELETE FROM x",)),
        ("ont.po_item", ("id",)),
        ("ont.po_item", ()),
    ],
)
def test_update_sql_refuses_bad_identifiers_and_key_columns(
    table: str, columns: Sequence[str]
) -> None:
    with pytest.raises(ValueError):
        update_sql(table, "tmp_ont_po_item_upd", columns)


def test_apply_updates_counts_changed_and_unchanged_rows_and_passes_the_hash() -> None:
    cur = FakeCursor(rowcount=1)
    rows = [
        ("po.bpi.1", {"quantity": 5, "unit_price_eur": Decimal("2.00"), "_ont_hash": HASH_A}),
        ("po.bpi.2", {"quantity": 1, "unit_price_eur": Decimal("3.00"), "_ont_hash": HASH_B}),
    ]
    counts = apply_updates(
        cur,
        table="ont.po_item",
        columns=("quantity", "unit_price_eur"),
        rows=rows,
        load_id="synth-20261213T090000Z",
        loaded_at=AT,
    )
    assert counts == TableCounts(inserted=0, updated=1, unchanged=1)
    assert cur.copy_sql == [
        "COPY tmp_ont_po_item_upd (id, quantity, unit_price_eur, _ont_hash) FROM STDIN"
    ]
    assert cur.copied == [
        ("po.bpi.1", 5, Decimal("2.00"), HASH_A),
        ("po.bpi.2", 1, Decimal("3.00"), HASH_B),
    ]
    sql, params = cur.statements[-1]
    assert sql == update_sql("ont.po_item", "tmp_ont_po_item_upd", ("quantity", "unit_price_eur"))
    assert params == {"load_id": "synth-20261213T090000Z", "loaded_at": AT}


# --- disk guard (spec §0 rule 6, O5) ------------------------------------------------------------


class Usage(NamedTuple):
    total: int
    used: int
    free: int


def _usage(free_bytes: int) -> Usage:
    total = 100 * GIB
    return Usage(total=total, used=total - free_bytes, free=free_bytes)


def test_require_free_returns_whole_gigabytes_at_or_above_the_minimum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda _path: _usage(int(15.4 * GIB)))
    assert require_free(tmp_path, 15) == 15
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda _path: _usage(53 * GIB))
    assert require_free(tmp_path) == 53


def test_require_free_raises_below_the_minimum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(diskguard.shutil, "disk_usage", lambda _path: _usage(int(14.9 * GIB)))
    with pytest.raises(DiskError, match="free space below 15 GB"):
        require_free(tmp_path, 15)
