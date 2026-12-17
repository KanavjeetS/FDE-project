"""The lead-time dataset (Phase 4, task 4.11; PHASE_4_PLAN section 3.13). No database."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from ct_logic.leadtime import dataset
from ct_logic.leadtime.dataset import Item
from ct_logic.paths import read_sql

DATA_END = datetime(2018, 12, 31, tzinfo=UTC)
TWO_WAY_FLOW = "THREE_WAY_INV_AFTER_GR"


def at(month: int, day: int, hour: int = 10) -> datetime:
    return datetime(2018, month, day, hour, tzinfo=UTC)


def make(
    item_id: str,
    c_at: datetime,
    gr_at: datetime | None = None,
    *,
    tsq: str | None = "OK",
    supplier: str = "sup.bpi.S1",
    net: str = "1000.00",
    promised: date | None = None,
) -> Item:
    return Item(
        item_id=item_id,
        supplier_id=supplier,
        flow_type=TWO_WAY_FLOW,
        spend_area="Goods",
        doc_type="NB",
        net_value_eur=Decimal(net),
        promised_date=promised,
        c_at=c_at,
        gr_first_at=gr_at,
        gr_ev_tsq=tsq if gr_at is not None else None,
    )


# -- definitions ---------------------------------------------------------------------------------


def test_the_horizon_is_180_days_and_the_split_is_fixed() -> None:
    assert dataset.HORIZON_DAYS == 180
    assert dataset.EARLIEST_CREATE.isoformat() == "2018-01-01T00:00:00+00:00"


def test_the_exclusion_reasons_are_the_four_of_section_3_13() -> None:
    assert dataset.REASONS == ("censored", "gr_before_po", "bad_ts", "no_follow_up")


@pytest.mark.parametrize(
    ("value", "band"),
    [
        (Decimal("0"), 0),
        (Decimal("99.99"), 0),
        (Decimal("100"), 1),
        (Decimal("999.99"), 1),
        (Decimal("1000"), 2),
        (Decimal("9999.99"), 2),
        (Decimal("10000"), 3),
        (Decimal("99999.99"), 3),
        (Decimal("100000"), 4),
        (Decimal("250000.50"), 4),
    ],
)
def test_value_band_edges(value: Decimal, band: int) -> None:
    assert dataset.value_band(value) == band


def test_lead_days_is_a_decimal_with_four_places() -> None:
    lead = dataset.lead_days(at(1, 1), at(1, 2, 11))
    assert lead == Decimal("1.0417")
    assert dataset.lead_days(at(1, 1), at(1, 1)) == Decimal("0.0000")


def test_lead_days_is_negative_when_the_receipt_comes_first() -> None:
    assert dataset.lead_days(at(1, 10), at(1, 9)) == Decimal("-1.0000")


# -- classify ------------------------------------------------------------------------------------


def test_a_receipt_within_the_horizon_is_a_target() -> None:
    assert dataset.classify(make("a", at(1, 1), at(1, 10)), DATA_END) == "ok"


def test_a_receipt_on_the_same_day_has_lead_zero_and_is_a_target() -> None:
    assert dataset.classify(make("a", at(1, 1), at(1, 1)), DATA_END) == "ok"


def test_no_receipt_is_censored() -> None:
    assert dataset.classify(make("a", at(3, 1)), DATA_END) == "censored"


def test_a_receipt_after_the_horizon_is_censored() -> None:
    item = make("a", at(1, 1), at(1, 1) + timedelta(days=181))
    assert dataset.classify(item, DATA_END) == "censored"


def test_a_receipt_exactly_at_the_horizon_is_a_target() -> None:
    item = make("a", at(1, 1), at(1, 1) + timedelta(days=180))
    assert dataset.classify(item, DATA_END) == "ok"


def test_a_receipt_before_the_order_is_gr_before_po() -> None:
    assert dataset.classify(make("a", at(5, 10), at(5, 1)), DATA_END) == "gr_before_po"


def test_a_receipt_with_bad_quality_is_bad_ts() -> None:
    assert (
        dataset.classify(
            make("a", at(6, 1), datetime(1948, 1, 26, tzinfo=UTC), tsq="PRE_2018"), DATA_END
        )
        == "bad_ts"
    )


def test_a_receipt_with_no_quality_is_bad_ts() -> None:
    assert dataset.classify(make("a", at(6, 1), at(6, 5), tsq=None), DATA_END) == "bad_ts"


def test_a_window_that_runs_past_the_data_is_no_follow_up() -> None:
    assert dataset.classify(make("a", at(12, 20), at(12, 25)), DATA_END) == "no_follow_up"


def test_the_window_end_is_exact_at_the_data_end() -> None:
    # c + 180 days == data_end is still complete; one second later is not.
    c_at = DATA_END - timedelta(days=180)
    assert dataset.classify(make("a", c_at, c_at), DATA_END) == "ok"
    later = make("a", c_at + timedelta(seconds=1), c_at + timedelta(seconds=1))
    assert dataset.classify(later, DATA_END) == "no_follow_up"


def test_no_follow_up_wins_over_the_other_reasons() -> None:
    late = make("a", at(12, 20), datetime(1948, 1, 1, tzinfo=UTC), tsq="PRE_2018")
    assert dataset.classify(late, DATA_END) == "no_follow_up"


# -- history: prior suppliers' receipts ----------------------------------------------------------


def test_the_later_item_sees_the_earlier_receipt_as_prior() -> None:
    a = make("A", at(1, 1), at(1, 10))
    b = make("B", at(1, 5), at(1, 20))
    c = make("C", at(1, 15))
    prior = dataset.prior_history([a, b, c])
    assert prior["C"] == dataset.Prior(n=1, median=Decimal("9.0000"))
    assert prior["B"] == dataset.Prior(n=0, median=None)


def test_a_receipt_on_the_query_day_is_not_prior() -> None:
    x = make("X", at(1, 1), at(1, 10))
    y = make("Y", at(1, 10), at(1, 20))
    assert dataset.prior_history([x, y])["Y"] == dataset.Prior(n=0, median=None)


def test_prior_history_is_per_supplier() -> None:
    a = make("A", at(1, 1), at(1, 10), supplier="sup.bpi.S1")
    c = make("C", at(1, 15), supplier="sup.bpi.S2")
    assert dataset.prior_history([a, c])["C"] == dataset.Prior(n=0, median=None)


def test_prior_history_takes_only_receipts_that_are_ok_and_not_negative() -> None:
    bad = make("bad", at(1, 1), at(1, 2), tsq="FUTURE")
    negative = make("neg", at(1, 3), at(1, 1))
    c = make("C", at(1, 15))
    assert dataset.prior_history([bad, negative, c])["C"] == dataset.Prior(n=0, median=None)


def test_the_median_of_an_even_count_is_the_mean_of_the_middle_two() -> None:
    priors = [
        make("p2", at(1, 1), at(1, 3)),  # lead 2
        make("p4", at(1, 1), at(1, 5)),  # lead 4
        make("p6", at(1, 1), at(1, 7)),  # lead 6
        make("p8", at(1, 1), at(1, 9)),  # lead 8
    ]
    query = make("Q", at(2, 1))
    assert dataset.prior_history([*priors, query])["Q"] == dataset.Prior(
        n=4, median=Decimal("5.0000")
    )


def test_prior_history_is_the_same_for_any_input_order() -> None:
    items = [make("A", at(1, 1), at(1, 10)), make("B", at(1, 5), at(1, 20)), make("C", at(1, 15))]
    assert dataset.prior_history(items) == dataset.prior_history(list(reversed(items)))


# -- build: exclusions and rows ------------------------------------------------------------------


def _six() -> list[Item]:
    return [
        make("ok-1", at(3, 1), at(3, 11), net="1000.00"),  # lead 10
        make("ok-2", at(4, 1), at(4, 1), net="99.99"),  # lead 0
        make("censored", at(3, 1)),
        make("gr-before-po", at(5, 10), at(5, 1)),
        make("bad-ts", at(6, 1), datetime(1948, 1, 26, tzinfo=UTC), tsq="PRE_2018"),
        make("no-follow-up", at(12, 20), at(12, 25)),
    ]


def test_build_counts_each_exclusion_reason_once() -> None:
    result = dataset.build(_six(), DATA_END)
    assert result.considered == 6
    assert result.excluded == {"censored": 1, "gr_before_po": 1, "bad_ts": 1, "no_follow_up": 1}
    assert [row["item_id"] for row in result.rows] == ["ok-1", "ok-2"]
    assert result.considered == len(result.rows) + sum(result.excluded.values())


def test_build_reports_zero_for_a_reason_that_did_not_occur() -> None:
    result = dataset.build([make("ok", at(3, 1), at(3, 11))], DATA_END)
    assert result.excluded == {"censored": 0, "gr_before_po": 0, "bad_ts": 0, "no_follow_up": 0}


def test_a_row_carries_the_features_and_the_target() -> None:
    items = [
        make("A", at(1, 1), at(1, 10), net="99.99", promised=date(2018, 1, 9)),
        make("B", at(1, 5), at(1, 20)),
        make("C", at(1, 15), at(1, 25)),
    ]
    rows = {row["item_id"]: row for row in dataset.build(items, DATA_END).rows}
    row = rows["C"]
    assert row["lead_days"] == Decimal("10.0000")
    # A's receipt (01-10) is before C's order (01-15); B's (01-20) is not.
    assert row["sup_n_prior"] == 1
    assert row["sup_median_prior"] == Decimal("9.0000")
    assert row["month"] == 1
    assert row["spend_area"] == "Goods"
    assert row["flow_type"] == TWO_WAY_FLOW
    assert row["doc_type"] == "NB"
    assert row["value_band"] == 2
    assert row["promised_date"] is None
    assert rows["A"]["value_band"] == 0
    assert rows["A"]["promised_date"] == date(2018, 1, 9)


def test_the_rows_are_sorted_by_item_id() -> None:
    items = [make("z", at(3, 1), at(3, 5)), make("a", at(3, 1), at(3, 5))]
    ids = [row["item_id"] for row in dataset.build(items, DATA_END).rows]
    assert ids == ["a", "z"]


def test_prior_features_are_not_taken_from_the_row_itself() -> None:
    # The history of an item never counts its own receipt, even when it lands on the same day.
    only = make("solo", at(1, 1), at(1, 1))
    rows = dataset.build([only], DATA_END).rows
    assert rows[0]["sup_n_prior"] == 0
    assert rows[0]["sup_median_prior"] is None


# -- hash ----------------------------------------------------------------------------------------


def test_the_dataset_hash_is_stable_and_sees_every_value() -> None:
    rows = dataset.build(_six(), DATA_END).rows
    first = dataset.dataset_sha256(rows)
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert dataset.dataset_sha256(dataset.build(_six(), DATA_END).rows) == first
    changed = [dict(rows[0], lead_days=Decimal("10.0001")), *rows[1:]]
    assert dataset.dataset_sha256(changed) != first


def test_the_hash_writes_the_lead_with_four_places() -> None:
    rows = dataset.build([make("a", at(3, 1), at(3, 11))], DATA_END).rows
    assert "10.0000" in dataset.canonical_rows(rows)


def test_a_replaced_item_changes_only_its_own_row() -> None:
    items = _six()
    moved = [replace(items[0], net_value_eur=Decimal("100000.00")), *items[1:]]
    before = dataset.build(items, DATA_END).rows
    after = dataset.build(moved, DATA_END).rows
    assert before[0]["value_band"] == 2
    assert after[0]["value_band"] == 4
    assert before[1:] == after[1:]


# -- SQL and parameters --------------------------------------------------------------------------


def test_the_sql_reads_the_built_facts_and_the_order_and_has_no_clock() -> None:
    sql = read_sql("leadtime_dataset.sql")
    assert "feat.item_facts" in sql
    assert "ont.purchase_order" in sql
    assert "f.src_system = 'bpi'" in sql
    assert "starts_with(f.flow_type, 'THREE_WAY_')" in sql
    assert "f.flow_type = 'CONSIGNMENT'" in sql
    assert "pc.ts_quality = 'OK'" in sql
    assert "%(act_cancel)s::text[]" in sql
    assert "%(goods_receipt)s" in sql
    assert "%(earliest)s" in sql
    assert "%(as_of)s" not in sql
    assert sql.rstrip().endswith('ORDER BY b.item_id COLLATE "C"')


def test_params_take_the_cancel_names_and_the_fixed_constants() -> None:
    activities = {"cancel": ("Cancel Invoice Receipt", "Delete Purchase Order Item")}
    params = dataset.params(activities)
    assert params["act_cancel"] == ["Cancel Invoice Receipt", "Delete Purchase Order Item"]
    assert params["goods_receipt"] == "Record Goods Receipt"
    assert params["earliest"] == datetime(2018, 1, 1, tzinfo=UTC)
