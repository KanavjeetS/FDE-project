"""Task 3.9, runner (spec §2.6, §2.7): order, column map, and run/record logic with fakes.

No database here: the generators are replaced by fakes, and record_run is replaced by a recorder.
The live checks (rerun is a no-op, exact quantities, catalog classes) are in tests/smoke.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any, cast

import psycopg
import pytest

from ct_loader.runlog import TableCounts
from ct_loader.synth import (
    authority,
    email,
    invoice_no,
    lei,
    prices,
    promised,
    qty_price,
    terms,
)
from ct_loader.synth import run as run_mod
from ct_loader.synth.common import GenResult, SynthError, fingerprint

Conn = psycopg.Connection[tuple[object, ...]]
LOADED_AT = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
SEED = "seed-that-must-never-appear-in-records"

# Every (table, column) the generators write (spec §2.4 and §2.5), with its class (spec §2.1).
WRITTEN: Mapping[tuple[str, str], str] = {
    ("ont.po_item", "quantity"): "synthetic",
    ("ont.po_item", "unit_price_eur"): "synthetic",
    ("ont.goods_receipt", "quantity"): "synthetic",
    ("ont.po_item", "promised_date"): "synthetic",
    ("ont.invoice", "supplier_invoice_no"): "synthetic",
    ("ont.supplier", "payment_terms"): "synthetic",
    ("ont.invoice", "due_date"): "derived",
    ("ont.employee", "approval_limit_eur"): "synthetic",
    ("ont.purchase_order", "approved_by_id"): "assigned_for_teaching",
    ("ont.process_event", "price_before_eur"): "synthetic",
    ("ont.process_event", "price_after_eur"): "synthetic",
    ("ont.legal_entity", "lei"): "synthetic",
    ("ont.legal_entity", "legal_name"): "synthetic",
    ("ont.legal_entity", "status"): "synthetic",
    ("ont.legal_entity", "jurisdiction"): "synthetic",
    ("ont.legal_entity", "reporting_exceptions"): "synthetic",
    ("ont.legal_entity", "parent_id"): "assigned_for_teaching",
    ("ont.supplier", "legal_entity_id"): "assigned_for_teaching",
    ("ont.supplier", "contact_email"): "synthetic",
    ("ont.email", "message_id"): "synthetic",
    ("ont.email", "subject"): "synthetic",
    ("ont.email", "sent_at"): "synthetic",
    ("ont.email", "direction"): "synthetic",
    ("ont.email", "status"): "synthetic",
    ("ont.email", "supplier_id"): "assigned_for_teaching",
}
MODULES: Mapping[str, object] = {
    "qty_price": qty_price,
    "promised": promised,
    "invoice_no": invoice_no,
    "terms": terms,
    "authority": authority,
    "prices": prices,
    "lei": lei,
    "email": email,
}


class FakeConn:
    """Counts transactions; the runner only enters them, it never runs SQL on this fake."""

    def __init__(self) -> None:
        self.transactions = 0

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        self.transactions += 1
        yield

    def cursor(self) -> object:
        return object()


def _fake_conn() -> Conn:
    return cast(Conn, FakeConn())


def _fake_generator(name: str, calls: list[str]) -> Callable[..., GenResult]:
    def generate(conn: object, *, seed: str, load_id: str, loaded_at: datetime) -> GenResult:
        calls.append(name)
        return GenResult(
            name=name,
            version="1",
            counts={f"ont.{name}": TableCounts(inserted=0, updated=1, unchanged=0)},
            rows_out=1,
            output_sha256="0" * 64,
            params={"fake": name},
        )

    return generate


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every generator replaced by a fake that records its name when called."""
    recorded: list[str] = []
    for name in run_mod.ORDER:
        monkeypatch.setitem(run_mod.GENERATORS, name, _fake_generator(name, recorded))
    return recorded


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every record_run call, as keyword arguments."""
    recorded: list[dict[str, Any]] = []

    def fake_record(cur: object, **kwargs: Any) -> None:
        recorded.append(kwargs)

    monkeypatch.setattr(run_mod, "record_run", fake_record)
    return recorded


# --- order and registry -------------------------------------------------------------------------


def test_order_is_the_spec_order() -> None:
    assert run_mod.ORDER == (
        "qty_price",
        "promised",
        "invoice_no",
        "terms",
        "authority",
        "prices",
        "lei",
        "email",
    )


def test_qty_price_runs_before_prices() -> None:
    assert run_mod.ORDER.index("qty_price") < run_mod.ORDER.index("prices")


def test_every_generator_has_a_module_name_equal_to_its_name() -> None:
    for name, module in MODULES.items():
        assert getattr(module, "NAME") == name  # noqa: B009 - module constants, typed loosely
    assert set(run_mod.GENERATORS) == set(run_mod.ORDER) == set(MODULES)


# --- column map ---------------------------------------------------------------------------------


def test_synth_columns_cover_every_written_column() -> None:
    assert set(run_mod.SYNTH_COLUMNS) == set(WRITTEN)


def test_synth_columns_have_the_spec_classes() -> None:
    assert dict(run_mod.SYNTH_COLUMNS) == dict(WRITTEN)


def test_invoice_due_date_is_the_only_derived_column() -> None:
    derived = [key for key, value in run_mod.SYNTH_COLUMNS.items() if value == "derived"]
    assert derived == [("ont.invoice", "due_date")]


# --- run ----------------------------------------------------------------------------------------


def test_run_calls_every_generator_in_order(
    calls: list[str], records: list[dict[str, Any]]
) -> None:
    results = run_mod.run(_fake_conn(), seed=SEED, load_id="synth-test-1", loaded_at=LOADED_AT)
    assert calls == list(run_mod.ORDER)
    assert list(results) == list(run_mod.ORDER)


def test_run_only_keeps_the_spec_order(calls: list[str], records: list[dict[str, Any]]) -> None:
    run_mod.run(
        _fake_conn(),
        seed=SEED,
        load_id="synth-test-2",
        loaded_at=LOADED_AT,
        only=["prices", "qty_price"],
    )
    assert calls == ["qty_price", "prices"]


def test_run_refuses_an_unknown_generator(calls: list[str], records: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError, match="unknown generator"):
        run_mod.run(
            _fake_conn(),
            seed=SEED,
            load_id="synth-test-3",
            loaded_at=LOADED_AT,
            only=["nope"],
        )
    assert calls == []


def test_run_records_one_row_per_generator_without_the_seed(
    calls: list[str], records: list[dict[str, Any]]
) -> None:
    run_mod.run(_fake_conn(), seed=SEED, load_id="synth-test-4", loaded_at=LOADED_AT)
    assert [record["generator"] for record in records] == list(run_mod.ORDER)
    for record in records:
        assert record["load_id"] == "synth-test-4"
        assert record["seed_fp"] == fingerprint(SEED)
        assert SEED not in repr(record)


def test_each_generator_runs_in_its_own_transaction(
    calls: list[str], records: list[dict[str, Any]]
) -> None:
    conn = FakeConn()
    run_mod.run(cast(Conn, conn), seed=SEED, load_id="synth-test-5", loaded_at=LOADED_AT)
    assert conn.transactions == len(run_mod.ORDER)


# --- helpers ------------------------------------------------------------------------------------


def test_parse_only_accepts_comma_separated_names() -> None:
    assert run_mod.parse_only(None) is None
    assert run_mod.parse_only("qty_price, prices") == ("qty_price", "prices")


def test_parse_only_refuses_an_unknown_name() -> None:
    with pytest.raises(ValueError, match="unknown generator"):
        run_mod.parse_only("qty_price,bogus")


def test_digest_rows_depends_on_values_and_nulls() -> None:
    base = run_mod.digest_rows([("a", "1.00"), ("b", None)])
    assert base == run_mod.digest_rows([("a", "1.00"), ("b", None)])
    assert base != run_mod.digest_rows([("a", "1.00"), ("b", "None")])
    assert base != run_mod.digest_rows([("a", "1.01"), ("b", None)])


def test_table_name_must_be_an_ont_table() -> None:
    with pytest.raises(ValueError, match="not an ont table"):
        run_mod.check_table("stg.bpi_event")


# --- main ---------------------------------------------------------------------------------------


def test_main_refuses_to_run_without_a_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mod, "settings", lambda: {})

    def no_connection(*args: object, **kwargs: object) -> None:
        raise AssertionError("the seed must be checked before the database is opened")

    monkeypatch.setattr(run_mod, "connect_loader", no_connection)
    with pytest.raises(SynthError) as raised:
        run_mod.main([])
    assert "CT_SYNTH_SEED is not set" in str(raised.value)
    assert SEED not in str(raised.value)
