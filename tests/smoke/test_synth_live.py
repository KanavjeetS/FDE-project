"""Live checks of the synthetic layer (Phase 3, task 3.9; spec §2.7).

They need the BPI ontology built (`ont` holds `_src_system = 'bpi'` rows) and CT_SYNTH_SEED set in
the learner .env. Every test runs inside one transaction that is rolled back, so the database keeps
no change made by a test. The seed is read from the environment and is never printed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest

from ct_dataplane.db import settings
from ct_loader.db import connect_loader
from ct_loader.synth import run as run_mod
from ct_loader.synth.common import seed_from_env
from ct_loader.synth.run import SYNTH_COLUMNS, content_hash, run

Conn = psycopg.Connection[tuple[object, ...]]
OTHER_SEED_SUFFIX = "-other-seed-for-a-test"
LOADED_AT = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)


@pytest.fixture
def loader() -> Iterator[Conn]:
    """A ct_loader connection. One statement opens the transaction, so each generator's own
    transaction becomes a savepoint, and the rollback at the end undoes everything."""
    conn = connect_loader()
    conn.execute("SELECT 1")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def seed() -> str:
    return seed_from_env(settings())


def _scalar(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def _require_bpi_build(conn: Conn) -> None:
    built = _scalar(conn, "SELECT count(*) FROM ont.po_item WHERE _src_system = 'bpi'")
    assert isinstance(built, int)
    assert built > 0, "the BPI ontology is not built: run build-ont first"


def test_rerun_is_noop(loader: Conn, seed: str) -> None:
    _require_bpi_build(loader)
    first = run(loader, seed=seed, load_id="synth-live-test-a", loaded_at=LOADED_AT)
    second = run(loader, seed=seed, load_id="synth-live-test-b", loaded_at=LOADED_AT)
    assert list(first) == list(second) == list(run_mod.ORDER)
    for name in run_mod.ORDER:
        assert second[name].output_sha256 == first[name].output_sha256, name
        for table, count in second[name].counts.items():
            assert count.inserted == 0, (name, table)
            assert count.updated == 0, (name, table)


def test_other_seed_changes_hashes(loader: Conn, seed: str) -> None:
    _require_bpi_build(loader)
    current = run(
        loader, seed=seed, load_id="synth-live-test-c", loaded_at=LOADED_AT, only=["qty_price"]
    )
    other = run(
        loader,
        seed=seed + OTHER_SEED_SUFFIX,
        load_id="synth-live-test-d",
        loaded_at=LOADED_AT,
        only=["qty_price"],
    )
    assert other["qty_price"].output_sha256 != current["qty_price"].output_sha256


def test_build_ont_keeps_synth_values(loader: Conn) -> None:
    """The builder writes only bpi rows whose hash changed. Here: no bpi po item lost its values.

    The full re-run of build-ont is not part of this test (build_ont commits its own work); the
    owner runs it when needed, then `make seed` runs synth and plant again (spec §0 rule 4).
    """
    _require_bpi_build(loader)
    missing = _scalar(
        loader,
        "SELECT count(*) FROM ont.po_item WHERE _src_system = 'bpi' "
        "AND (quantity IS NULL OR unit_price_eur IS NULL OR promised_date IS NULL)",
    )
    assert missing == 0


def test_qty_price_exact(loader: Conn) -> None:
    _require_bpi_build(loader)
    bad = _scalar(
        loader,
        "SELECT count(*) FROM ont.po_item WHERE quantity IS NULL OR unit_price_eur IS NULL "
        "OR abs(quantity * unit_price_eur - net_value_eur) > 0.01",
    )
    assert bad == 0


def test_catalog_classes(loader: Conn) -> None:
    for (table, column), expected in SYNTH_COLUMNS.items():
        object_type = table.removeprefix("ont.")
        actual = _scalar(
            loader,
            "SELECT provenance_class FROM ont.property WHERE object_type = %s AND name = %s",
            (object_type, column),
        )
        assert actual == expected, f"{object_type}.{column}"


def test_seed_not_stored(loader: Conn, seed: str) -> None:
    _require_bpi_build(loader)
    stored = _scalar(
        loader,
        "SELECT count(*) FROM stg.syn_run WHERE strpos(params::text, %s) > 0",
        (seed,),
    )
    assert stored == 0
    in_log = _scalar(
        loader,
        "SELECT count(*) FROM ops.load_run WHERE strpos(counts::text, %s) > 0",
        (seed,),
    )
    assert in_log == 0


def test_content_hash_is_stable(loader: Conn) -> None:
    _require_bpi_build(loader)
    assert content_hash(loader, "ont.po_item") == content_hash(loader, "ont.po_item")
