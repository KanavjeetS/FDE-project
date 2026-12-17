"""Unit tests for the streaming XES stager (Phase 3, task 3.4) on fixtures/bpi_mini.xes.

Parsing, ids, typing and hashing only: nothing here opens a database connection. The staging into
stg.bpi_case and stg.bpi_event is tested in tests/smoke/test_stage_xes_live.py.

Fixture facts: 3 traces, 11 events (5, 2, 4); cases 4500000001_00010 and _00020 share one PO
(companyID_0000, 4500000001), case 4500000002_00010 is companyID_0001.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from ct_loader import stage_xes
from ct_loader.stage_xes import StageError, iter_traces, row_hash

FIXTURE = Path(__file__).parent / "fixtures" / "bpi_mini.xes"


@pytest.fixture
def traces() -> list[stage_xes.Trace]:
    return list(iter_traces(FIXTURE))


def _write_xes(path: Path, body: str) -> Path:
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<log xes.version="1.0" xmlns="http://www.xes-standard.org/">\n'
        f"{body}\n</log>\n",
        encoding="utf-8",
    )
    return path


def test_iter_traces_counts(traces: list[stage_xes.Trace]) -> None:
    assert len(traces) == 3
    assert [len(trace.events) for trace in traces] == [5, 2, 4]
    assert sum(len(trace.events) for trace in traces) == 11
    assert len({(t.case.company, t.case.purchasing_document) for t in traces}) == 2


def test_event_ids_positional(traces: list[stage_xes.Trace]) -> None:
    ids = [event.event_id for event in traces[0].events]
    assert ids == [f"4500000001_00010.{n:04d}" for n in range(1, 6)]
    assert [event.seq for event in traces[0].events] == [1, 2, 3, 4, 5]


def test_ts_raw_kept_verbatim(traces: list[stage_xes.Trace]) -> None:
    dated_1948 = traces[0].events[4]
    assert dated_1948.ts_raw == "1948-01-26T23:59:00.000+01:00"
    assert dated_1948.occurred_at == datetime(1948, 1, 26, 22, 59, tzinfo=UTC)


def test_naive_timestamp_is_utc(traces: list[stage_xes.Trace]) -> None:
    naive = traces[2].events[0]
    assert naive.ts_raw == "2019-03-01T08:15:00.000"
    assert naive.occurred_at == datetime(2019, 3, 1, 8, 15, tzinfo=UTC)
    assert naive.occurred_at.tzinfo is UTC


def test_tied_events_keep_file_order(traces: list[stage_xes.Trace]) -> None:
    tied = [e for e in traces[0].events if e.occurred_at == datetime(2018, 6, 2, 9, tzinfo=UTC)]
    assert [e.event_id for e in tied] == ["4500000001_00010.0002", "4500000001_00010.0003"]


def test_missing_user_is_null(traces: list[stage_xes.Trace]) -> None:
    no_user = traces[1].events[1]
    assert no_user.user_code is None
    assert traces[1].events[0].user_code == "USER_02"


def test_list_attribute_kept(traces: list[stage_xes.Trace]) -> None:
    assert traces[2].case.attrs["Comments"] == ["first", "second"]


def test_bool_parse(traces: list[stage_xes.Trace]) -> None:
    assert traces[0].case.gr_based_inv_verif is True  # "TRUE"
    assert traces[0].case.goods_receipt is True  # "true"
    assert traces[1].case.gr_based_inv_verif is False  # "FALSE"
    assert traces[1].case.goods_receipt is False
    assert traces[2].case.gr_based_inv_verif is None  # "maybe": NULL, the text stays in attrs
    assert traces[2].case.attrs["GR-Based Inv. Verif."] == "maybe"


def test_empty_spend_text_is_null_and_attrs_keep_it(traces: list[stage_xes.Trace]) -> None:
    case = traces[0].case
    assert case.spend_area_text is None
    assert case.attrs["Spend area text"] == ""
    assert traces[2].case.spend_area_text == "IT"


def test_net_worth_parsed_and_unparsable_kept_raw(traces: list[stage_xes.Trace]) -> None:
    parsed = traces[0].events[0]
    assert parsed.net_worth_raw == "1200.00"
    assert parsed.net_worth_eur == Decimal("1200.00")
    unparsable = traces[2].events[0]
    assert unparsable.net_worth_raw == "n/a"
    assert unparsable.net_worth_eur is None


def test_row_hash_stable_and_excludes_dq_columns(traces: list[stage_xes.Trace]) -> None:
    event = traces[0].events[1]
    values: dict[str, object] = {
        "event_id": event.event_id,
        "case_id": event.case_id,
        "seq": event.seq,
        "activity": event.activity,
        "ts_raw": event.ts_raw,
        "occurred_at": event.occurred_at,
        "user_code": event.user_code,
        "org_resource": event.org_resource,
        "net_worth_raw": event.net_worth_raw,
        "net_worth_eur": event.net_worth_eur,
        "attrs": event.attrs,
    }
    digest = row_hash(values)
    assert len(digest) == 64
    assert row_hash(dict(values)) == digest
    with_bookkeeping = {
        **values,
        "_load_id": "stage_xes-20261213T090507Z",
        "_loaded_at": datetime(2026, 12, 13, tzinfo=UTC),
        "_row_hash": "f" * 64,
        "ts_quality": "TIED",
        "tie_group": "4500000001_00010@2018-06-02T09:00:00.000000Z",
    }
    assert row_hash(with_bookkeeping) == digest
    assert row_hash({**values, "user_code": "USER_99"}) != digest


def test_row_hash_formats_time_in_utc_and_money_as_text() -> None:
    base: dict[str, object] = {"occurred_at": datetime(2019, 3, 1, 9, 15, tzinfo=UTC)}
    shifted: dict[str, object] = {
        "occurred_at": datetime(2019, 3, 1, 10, 15, tzinfo=timezone(timedelta(hours=1)))
    }
    assert row_hash(base) == row_hash(shifted)
    assert row_hash({"net_worth_eur": Decimal("1.50")}) != row_hash(
        {"net_worth_eur": Decimal("1.5")}
    )


def test_missing_case_id_raises(tmp_path: Path) -> None:
    path = _write_xes(
        tmp_path / "no_case.xes",
        '<trace><string key="Purchasing Document" value="1"/></trace>',
    )
    with pytest.raises(StageError, match="no case id"):
        list(iter_traces(path))


def test_missing_vendor_names_the_case(tmp_path: Path) -> None:
    path = _write_xes(
        tmp_path / "no_vendor.xes",
        '<trace><string key="concept:name" value="C1"/>'
        '<string key="Purchasing Document" value="1"/><string key="Item" value="1"/>'
        '<string key="Company" value="companyID_0000"/></trace>',
    )
    with pytest.raises(StageError, match=r"case C1.*Vendor"):
        list(iter_traces(path))


def test_event_without_timestamp_raises(tmp_path: Path) -> None:
    path = _write_xes(
        tmp_path / "no_time.xes",
        '<trace><string key="concept:name" value="C2"/>'
        '<string key="Purchasing Document" value="1"/><string key="Item" value="1"/>'
        '<string key="Company" value="companyID_0000"/><string key="Vendor" value="v"/>'
        '<event><string key="concept:name" value="Clear Invoice"/></event></trace>',
    )
    with pytest.raises(StageError, match="case C2"):
        list(iter_traces(path))


def test_unparsable_timestamp_raises(tmp_path: Path) -> None:
    path = _write_xes(
        tmp_path / "bad_time.xes",
        '<trace><string key="concept:name" value="C3"/>'
        '<string key="Purchasing Document" value="1"/><string key="Item" value="1"/>'
        '<string key="Company" value="companyID_0000"/><string key="Vendor" value="v"/>'
        '<event><string key="concept:name" value="Clear Invoice"/>'
        '<date key="time:timestamp" value="not a date"/></event></trace>',
    )
    with pytest.raises(StageError, match="case C3"):
        list(iter_traces(path))


def test_iterparse_clears_elements(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[ET.Element] = []
    real_iterparse = ET.iterparse

    def spy(source: object, events: tuple[str, ...] = ()) -> object:
        for event, element in real_iterparse(source, events=events):  # type: ignore[arg-type]
            if not captured:
                captured.append(element)  # the root, from the first start event
            yield event, element

    monkeypatch.setattr(ET, "iterparse", spy)
    traces = list(iter_traces(FIXTURE))
    assert len(traces) == 3
    assert len(captured) == 1
    assert len(captured[0]) == 0


def test_batches_hold_whole_traces(traces: list[stage_xes.Trace]) -> None:
    batches = list(stage_xes._batches(iter(traces), 2))
    assert len(batches) == 3
    assert [[len(t.events) for t in batch] for batch in batches] == [[5], [2], [4]]


def test_batches_group_until_the_event_count_is_reached(traces: list[stage_xes.Trace]) -> None:
    batches = list(stage_xes._batches(iter(traces), 7))
    assert [[len(t.events) for t in batch] for batch in batches] == [[5, 2], [4]]


def test_batch_size_must_be_positive() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        stage_xes.stage(
            None, FIXTURE, load_id="x", loaded_at=datetime(2026, 1, 1, tzinfo=UTC), batch_size=0
        )  # type: ignore[arg-type]


def test_duplicate_case_id_raises(tmp_path: Path) -> None:
    trace = (
        '<trace><string key="concept:name" value="C9"/>'
        '<string key="Purchasing Document" value="1"/><string key="Item" value="1"/>'
        '<string key="Company" value="companyID_0000"/><string key="Vendor" value="v"/></trace>'
    )
    path = _write_xes(tmp_path / "dup.xes", trace + trace)
    with pytest.raises(StageError, match=r"C9.*more than once"):
        list(stage_xes._distinct_cases(iter_traces(path)))
