"""The lead-time model (Phase 4, task 4.15; PHASE_4_PLAN sections 3.13, 7.1, L27). No database.

The synthetic population has lead = 5 + 3 x value_band + noise (noise from random.Random(7)), built
as Items and passed through dataset.build, so the features are the real ones of task 4.11.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from typing import Any

import pytest

from ct_logic import config
from ct_logic.leadtime import dataset, model
from ct_logic.leadtime.dataset import Dataset, Item

CFG = config.load()[0].leadtime
DATA_END = datetime(2030, 1, 1, tzinfo=UTC)
BANDS = ((1, 99.99), (100, 999.99), (1000, 9999.99), (10000, 99999.99), (100000, 150000))


def synthetic_items(n: int = 3000, seed: int = 7) -> list[Item]:
    rng = Random(seed)
    items: list[Item] = []
    for index in range(n):
        if index % 3 == 2:  # one third is ordered in the test window
            start = datetime(2018, 9, 1, tzinfo=UTC)
            c_at = start + timedelta(minutes=rng.randrange(0, 120 * 24 * 60))
        else:
            start = datetime(2018, 1, 1, tzinfo=UTC)
            c_at = start + timedelta(minutes=rng.randrange(0, 181 * 24 * 60))
        band = rng.randrange(5)
        low, high = BANDS[band]
        value = Decimal(str(round(rng.uniform(low, high), 2)))
        lead = 5 + 3 * band + rng.uniform(-2, 2)
        items.append(
            Item(
                item_id=f"poi.syn.{index:05d}",
                supplier_id=f"sup.syn.S{rng.randrange(20):02d}",
                flow_type=rng.choice(["THREE_WAY_INV_AFTER_GR", "CONSIGNMENT"]),
                spend_area=rng.choice(["A", "B", "C"]),
                doc_type=rng.choice(["NB", "UB"]),
                net_value_eur=value,
                promised_date=(c_at + timedelta(days=5 + 3 * band)).date(),
                c_at=c_at,
                gr_first_at=c_at + timedelta(days=lead),
                gr_ev_tsq="OK",
            )
        )
    return items


def constant_items(n: int = 600) -> list[Item]:
    items = synthetic_items(n, seed=11)
    return [
        Item(
            **{
                **item.__dict__,
                "gr_first_at": item.c_at + timedelta(days=10),
            }
        )
        for item in items
    ]


@pytest.fixture(scope="module")
def population() -> Dataset:
    return dataset.build(synthetic_items(), DATA_END)


@pytest.fixture(scope="module")
def trained(population: Dataset) -> model.Trained:
    return model.train(population.rows, CFG)


def test_percentile_interpolates_linearly() -> None:
    assert model.percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert model.percentile([5.0], 0.9) == 5.0
    assert model.percentile([0.0, 10.0], 0.9) == pytest.approx(9.0)


def test_pinball_loss_is_the_mean_of_the_asymmetric_errors() -> None:
    # y = 1, q = 1 -> 0; y = 2, q = 1 -> 0.5 x 1 = 0.5; mean 0.25
    assert model.pinball([1.0, 2.0], [1.0, 1.0], 0.5) == pytest.approx(0.25)
    # under-prediction at alpha 0.9 costs 0.9 per unit
    assert model.pinball([2.0], [1.0], 0.9) == pytest.approx(0.9)


def test_the_split_embargo_is_the_ceiling_of_the_train_p90() -> None:
    short = model.split_for(10.2, CFG)
    assert short.embargo_days == 11
    assert short.test_cutoff == datetime(2018, 9, 1, tzinfo=UTC)
    long = model.split_for(80.5, CFG)
    assert long.embargo_days == 81
    assert long.test_cutoff == datetime(2018, 9, 20, tzinfo=UTC)


def test_the_split_is_reported_and_the_test_rows_respect_it(trained: model.Trained) -> None:
    split = trained.report.split
    assert split.train_from == date(2018, 1, 1)
    assert split.train_to == date(2018, 7, 1)
    assert split.test_cutoff >= datetime(2018, 9, 1, tzinfo=UTC)
    assert split.test_cutoff >= datetime(2018, 7, 1, tzinfo=UTC) + timedelta(
        days=split.embargo_days
    )
    assert trained.report.train_rows + trained.report.test_rows <= 3000


def test_the_model_beats_the_baseline_on_both_quantiles(trained: model.Trained) -> None:
    metrics = trained.report.metrics
    assert float(metrics["pinball50"]) < float(metrics["base_pinball50"])
    assert float(metrics["pinball90"]) < float(metrics["base_pinball90"])
    assert trained.report.shipped is True


def test_p90_coverage_is_close_to_its_nominal_level(trained: model.Trained) -> None:
    coverage = float(trained.report.metrics["p90_coverage"])
    assert 0.8 <= coverage <= 0.97


def test_two_trainings_give_byte_equal_models(population: Dataset) -> None:
    first = model.train(population.rows, CFG)
    second = model.train(population.rows, CFG)
    assert first.p50_model == second.p50_model
    assert first.p90_model == second.p90_model
    assert first.report.to_json() == second.report.to_json()


def test_a_constant_target_cannot_beat_the_exact_baseline() -> None:
    flat = dataset.build(constant_items(), DATA_END)
    result = model.train(flat.rows, CFG)
    assert result.report.shipped is False


def test_no_feature_reads_a_row_completed_later(population: Dataset) -> None:
    # A future item: ordered after every other item and received after them too. Its receipt must
    # not change any earlier row's supplier history (sup_n_prior, sup_median_prior).
    future = Item(
        item_id="poi.syn.zzzzz",
        supplier_id="sup.syn.S00",
        flow_type="TWO_WAY",
        spend_area="A",
        doc_type="NB",
        net_value_eur=Decimal(50),
        promised_date=None,
        c_at=datetime(2018, 12, 1, tzinfo=UTC),
        gr_first_at=datetime(2018, 12, 2, tzinfo=UTC),
        gr_ev_tsq="OK",
    )
    extended = dataset.build([*synthetic_items(), future], DATA_END)
    before = {row["item_id"]: row for row in population.rows}
    after = {row["item_id"]: row for row in extended.rows}
    assert "poi.syn.zzzzz" in after
    # Rows ordered before the future receipt must not see it; rows ordered after it may (that is
    # history known at their own order time), so only the earlier rows are compared.
    checked = 0
    for item_id, row in before.items():
        if row["c_at"] >= future.gr_first_at:
            continue
        checked += 1
        assert after[item_id]["sup_n_prior"] == row["sup_n_prior"]
        assert after[item_id]["sup_median_prior"] == row["sup_median_prior"]
    assert checked > 1000


def test_open_items_are_predicted_only_when_the_model_shipped(trained: model.Trained) -> None:
    items = synthetic_items()
    as_of = datetime(2018, 10, 15, tzinfo=UTC)
    predicted = model.predictions(trained, items, as_of)
    open_ids = {
        item.item_id
        for item in items
        if item.c_at <= as_of and (item.gr_first_at is None or item.gr_first_at > as_of)
    }
    assert {row.item_id for row in predicted} == open_ids
    assert all(row.p50_days >= Decimal(0) for row in predicted)
    assert all(row.p90_days >= Decimal(0) for row in predicted)


def test_nothing_is_predicted_when_the_model_did_not_ship() -> None:
    flat = model.train(dataset.build(constant_items(), DATA_END).rows, CFG)
    assert model.predictions(flat, synthetic_items(), datetime(2018, 10, 15, tzinfo=UTC)) == []


def test_outputs_are_written_with_checksums(tmp_path: Path, trained: model.Trained) -> None:
    folder = model.write_outputs(trained, tmp_path)
    assert folder == tmp_path / "leadtime-1"
    assert (folder / "p50.txt").read_text(encoding="utf-8") == trained.p50_model
    assert (folder / "p90.txt").read_text(encoding="utf-8") == trained.p90_model
    sums = (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    for line in sums:
        digest, name = line.split("  ")
        data = (folder / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
    assert [line.split("  ")[1] for line in sums] == ["p50.txt", "p90.txt", "report.json"]
    assert (tmp_path / "leadtime-report.json").read_text(encoding="utf-8") == (
        trained.report.to_json() + "\n"
    )


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def fetchall(self) -> list[Any]:
        return []


class _Conn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Sequence[object] | None]] = []

    def execute(self, sql: str, params: Sequence[object] | None = None) -> _Cursor:
        self.calls.append((sql, params))
        return _Cursor(self)


def test_predictions_are_written_as_replaced_rows(trained: model.Trained) -> None:
    conn = _Conn()
    as_of = datetime(2018, 10, 15, tzinfo=UTC)
    written = model.write_predictions(
        conn,  # type: ignore[arg-type]
        model.predictions(trained, synthetic_items(), as_of),
        shipped=trained.report.shipped,
        run_id="logic-20261214T090000Z",
        as_of=as_of,
        model_version="1",
    )
    assert written > 0
    assert conn.calls[0][0].startswith("DELETE FROM feat.lead_time_pred")
    assert all(sql.startswith("INSERT INTO feat.lead_time_pred") for sql, _ in conn.calls[1:])
    assert len(conn.calls) == written + 1


def test_nothing_is_written_without_a_shipped_model() -> None:
    flat = model.train(dataset.build(constant_items(), DATA_END).rows, CFG)
    conn = _Conn()
    rows = model.predictions(flat, synthetic_items(), datetime(2018, 10, 15, tzinfo=UTC))
    assert (
        model.write_predictions(
            conn,  # type: ignore[arg-type]
            rows,
            shipped=flat.report.shipped,
            run_id="logic-20261214T090000Z",
            as_of=datetime(2018, 10, 15, tzinfo=UTC),
            model_version=flat.report.version,
        )
        == 0
    )
    assert conn.calls == []


def test_the_report_carries_the_fixed_seed_and_no_clock() -> None:
    dataset_rows = dataset.build(synthetic_items(300), DATA_END).rows
    result = model.train(dataset_rows, CFG)
    text = result.report.to_json()
    assert f'"seed":{CFG.seed}' in text.replace(" ", "")
    assert not any(stamp in text for stamp in ("started_at", "finished_at", "trained_at"))
    assert math.isfinite(float(result.report.metrics["pinball50"]))


def test_the_population_median_helpers_agree_with_percentile() -> None:
    assert model.median_of([3.0, 1.0, 2.0]) == 2.0
    assert model.ceil_days(10.0) == 10
    assert model.ceil_days(10.01) == 11
