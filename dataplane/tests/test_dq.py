"""Data-quality report tests (Phase 1, task 1.7). A fixture with known defects; no database."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from ct_dataplane import dq_report
from ct_dataplane.dq import (
    DateFlag,
    DeadLetterCount,
    DqInput,
    DqReport,
    ExactGroup,
    ManifestRow,
    NearLink,
    ReuseSummary,
    TieFlag,
    TsSummary,
    build_report,
    date_flags,
    headline,
    load_input,
    render_html,
    tie_flags,
)

HASH_A = "a" * 64
HASH_B = "b" * 64
LOADED = datetime(2026, 12, 8, 9, 0)


def _letters(i: int) -> str:
    """A letters-only word for index i, so no number ever hides in a word."""
    chars = []
    for _ in range(3):
        chars.append(chr(97 + i % 26))
        i //= 26
    return "".join(chars)


def _words(count: int, offset: int = 0) -> str:
    return " ".join(_letters(i + offset) for i in range(count))


def _row(
    manifest_id: int,
    *,
    source: str = "tabular",
    uri: str = "orders.csv",
    digest: str = HASH_A,
    acl: int = 1,
    payload: dict[str, object] | None = None,
) -> ManifestRow:
    return ManifestRow(
        manifest_id=manifest_id,
        source_system=source,
        source_uri=uri,
        content_hash=digest,
        acl_count=acl,
        payload=payload,
    )


def _orders(*dates: str) -> dict[str, object]:
    rows = [{"order_id": f"PO-{1000 + i}", "order_date": d} for i, d in enumerate(dates)]
    return {"columns": ["order_id", "order_date"], "rows": rows}


def test_the_1948_date_is_flagged_and_kept_as_written() -> None:
    flags = date_flags(_orders("1948-01-26", "2026-11-02"), "tabular:orders.csv")
    assert flags == (
        DateFlag(
            location="tabular:orders.csv",
            path="rows[0].order_date",
            value="1948-01-26",
            ts_quality="pre_2018",
        ),
    )


@pytest.mark.parametrize(
    ("value", "flagged"),
    [
        ("1948-01-26", True),
        ("1948-01-26 08:00:00", True),
        ("1948-01-26T08:00:00Z", True),
        ("2017-12-31", True),
        ("2018-01-01", False),
        ("2026-11-02", False),
        ("1948-02-30", False),
        ("PO-1948", False),
    ],
)
def test_only_real_dates_before_2018_are_flagged(value: str, flagged: bool) -> None:
    assert bool(date_flags(_orders(value), "tabular:orders.csv")) is flagged


def test_identical_content_at_two_locations_is_one_exact_group() -> None:
    rows = [
        _row(1, uri="orders.csv", payload={"text": _words(120)}),
        _row(2, uri="orders_archive.csv", payload={"text": _words(120)}),
    ]
    report = build_report(DqInput(manifests=tuple(rows), dead_letters=()))
    assert report.exact_groups == (
        ExactGroup(
            content_hash=HASH_A,
            locations=("tabular:orders.csv", "tabular:orders_archive.csv"),
        ),
    )
    assert report.near_links == ()


def test_one_location_is_not_a_duplicate_group() -> None:
    report = build_report(DqInput(manifests=(_row(1),), dead_letters=()))
    assert report.exact_groups == ()


def test_a_near_copy_with_one_word_changed_is_linked() -> None:
    base = _words(200)
    changed = " ".join([*base.split()[:100], "qqqqq", *base.split()[101:]])
    rows = [
        _row(1, uri="a.txt", digest=HASH_A, payload={"text": base}),
        _row(2, uri="b.txt", digest=HASH_B, payload={"text": changed}),
    ]
    report = build_report(DqInput(manifests=tuple(rows), dead_letters=()))
    assert report.near_links == (NearLink(left="tabular:a.txt", right="tabular:b.txt"),)


def test_a_changed_number_blocks_the_near_link() -> None:
    before = _words(100) + " net 30 days " + _words(100, offset=100)
    after = _words(100) + " net 60 days " + _words(100, offset=100)
    rows = [
        _row(1, uri="a.txt", digest=HASH_A, payload={"text": before}),
        _row(2, uri="b.txt", digest=HASH_B, payload={"text": after}),
    ]
    report = build_report(DqInput(manifests=tuple(rows), dead_letters=()))
    assert report.near_links == ()


def test_source_counts_show_versions_locations_contents_and_missing_acls() -> None:
    rows = [
        _row(1, uri="orders.csv", digest=HASH_A, acl=1),
        _row(2, uri="orders.csv", digest=HASH_B, acl=0),
        _row(3, source="s3", uri="orders.csv", digest=HASH_A, acl=2),
    ]
    report = build_report(DqInput(manifests=tuple(rows), dead_letters=()))
    counts = {s.source_system: s for s in report.sources}
    assert (counts["tabular"].versions, counts["tabular"].locations) == (2, 1)
    assert (counts["tabular"].contents, counts["tabular"].without_acl) == (2, 1)
    assert (counts["s3"].versions, counts["s3"].without_acl) == (1, 0)


def test_dead_letters_are_listed_sorted_by_connector() -> None:
    dead = (DeadLetterCount("tabular", 1), DeadLetterCount("erpnext", 2))
    report = build_report(DqInput(manifests=(), dead_letters=dead))
    assert report.dead_letters == (DeadLetterCount("erpnext", 2), DeadLetterCount("tabular", 1))


def test_the_headline_counts_what_the_report_found() -> None:
    rows = [
        _row(1, uri="orders.csv", digest=HASH_A, payload=_orders("1948-01-26")),
        _row(2, uri="orders_archive.csv", digest=HASH_A, payload=_orders("1948-01-26")),
    ]
    report = build_report(DqInput(manifests=tuple(rows), dead_letters=(DeadLetterCount("t", 1),)))
    assert headline(report) == [
        "Versions: 2 across 1 sources",
        "Exact duplicate groups: 1",
        "Near-duplicate links: 0",
        "Dates before 2018 or after load flagged (ts_quality = pre_2018 or future): 2",
        "Tied timestamp groups: 0",
        "Dead letters: 1",
    ]


class FakeDb:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        self.statements.append(sql)
        if "ops.dead_letter" in sql:
            return [("tabular", 1)]
        return [
            (1, "tabular", "orders.csv", HASH_A, {"columns": ["order_id"]}, 2, LOADED),
            (2, "s3", "orders.csv", HASH_B, None, 0, LOADED),
        ]


def test_load_input_reads_versions_acl_counts_and_dead_letters() -> None:
    db = FakeDb()
    data = load_input(db)
    assert data.manifests == (
        ManifestRow(
            manifest_id=1,
            source_system="tabular",
            source_uri="orders.csv",
            content_hash=HASH_A,
            acl_count=2,
            payload={"columns": ["order_id"]},
            loaded_on=LOADED.date(),
        ),
        ManifestRow(
            manifest_id=2,
            source_system="s3",
            source_uri="orders.csv",
            content_hash=HASH_B,
            acl_count=0,
            payload=None,
            loaded_on=LOADED.date(),
        ),
    )
    assert data.dead_letters == (DeadLetterCount("tabular", 1),)
    assert any("raw.manifest_acl" in sql for sql in db.statements)


def test_the_html_escapes_values_and_says_what_was_not_checked() -> None:
    row = _row(1, uri="<b>x</b>.csv", payload=_orders("1948-01-26"))
    report = build_report(DqInput(manifests=(row,), dead_letters=()))
    page = render_html(report, "2026-12-08 10:00 UTC")
    assert "&lt;b&gt;x&lt;/b&gt;.csv" in page
    assert "<b>x</b>" not in page
    assert "Tied timestamps" in page
    assert "Value mismatches" in page
    assert "1948-01-26" in page


def test_main_writes_the_html_and_prints_the_headline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_conn = SimpleNamespace(autocommit=False)
    data = DqInput(manifests=(_row(1, payload=_orders("1948-01-26")),), dead_letters=())
    monkeypatch.setattr(dq_report, "settings", lambda: {})
    monkeypatch.setattr(dq_report, "connect", lambda values: nullcontext(fake_conn))
    monkeypatch.setattr(dq_report, "load_input", lambda db: data)
    out = tmp_path / "report.html"
    assert dq_report.main(["--out", str(out)]) == 0
    assert "1948-01-26" in out.read_text(encoding="utf-8")
    assert (
        "Dates before 2018 or after load flagged (ts_quality = pre_2018 or future): 1"
        in capsys.readouterr().out
    )


def _xes(*cases: tuple[str, list[tuple[str, str]]]) -> dict[str, object]:
    """A XES payload as the connector stores it: cases of (activity, timestamp) events."""
    traces = [
        {
            "case_id": case,
            "events": [{"activity": act, "timestamp": stamp} for act, stamp in events],
        }
        for case, events in cases
    ]
    return {"format": "XES", "traces": traces}


def test_events_that_share_a_timestamp_in_one_case_are_a_tie() -> None:
    payload = _xes(
        (
            "C-1",
            [("Create", "2026-11-02T09:00:00+00:00"), ("Approve", "2026-11-02T09:00:00+00:00")],
        ),
        ("C-2", [("Create", "2026-11-02T10:00:00+00:00")]),
    )
    assert tie_flags(payload, "xes_ocel:sample.xes") == (
        TieFlag(
            location="xes_ocel:sample.xes",
            group="case C-1",
            timestamp="2026-11-02T09:00:00+00:00",
            count=2,
        ),
    )


def test_the_same_time_in_two_different_cases_is_not_a_tie() -> None:
    payload = _xes(
        ("C-1", [("Create", "2026-11-02T09:00:00+00:00")]),
        ("C-2", [("Create", "2026-11-02T09:00:00+00:00")]),
    )
    assert tie_flags(payload, "xes_ocel:sample.xes") == ()


def test_ocel_events_on_one_object_at_the_same_time_are_a_tie() -> None:
    payload = {
        "format": "OCEL",
        "objects": [],
        "events": [
            {
                "id": "e1",
                "type": "Create",
                "time": "2026-11-02T09:00:00+00:00",
                "relationships": [{"objectId": "PO-1", "qualifier": "order"}],
            },
            {
                "id": "e2",
                "type": "Approve",
                "time": "2026-11-02T09:00:00+00:00",
                "relationships": [{"objectId": "PO-1", "qualifier": "order"}],
            },
            {
                "id": "e3",
                "type": "Create",
                "time": "2026-11-02T09:00:00+00:00",
                "relationships": [{"objectId": "PO-2", "qualifier": "order"}],
            },
        ],
    }
    assert tie_flags(payload, "xes_ocel:sample.jsonocel") == (
        TieFlag(
            location="xes_ocel:sample.jsonocel",
            group="object PO-1",
            timestamp="2026-11-02T09:00:00+00:00",
            count=2,
        ),
    )


def test_one_event_related_twice_to_the_same_object_is_not_a_tie() -> None:
    payload = {
        "format": "OCEL",
        "objects": [],
        "events": [
            {
                "id": "e1",
                "type": "Create",
                "time": "2026-11-02T09:00:00+00:00",
                "relationships": [
                    {"objectId": "PO-1", "qualifier": "order"},
                    {"objectId": "PO-1", "qualifier": "again"},
                ],
            }
        ],
    }
    assert tie_flags(payload, "xes_ocel:sample.jsonocel") == ()


def test_a_payload_that_is_not_an_event_log_has_no_ties() -> None:
    assert tie_flags(_orders("1948-01-26"), "tabular:orders.csv") == ()
    assert tie_flags(None, "tabular:orders.csv") == ()


def test_a_tie_shows_in_the_report_and_the_html_and_is_not_listed_as_unchecked() -> None:
    row = _row(
        1,
        uri="sample.xes",
        source="xes_ocel",
        payload=_xes(("C-1", [("A", "same"), ("B", "same")])),
    )
    report = build_report(DqInput(manifests=(row,), dead_letters=()))
    assert len(report.tie_flags) == 1
    assert "Tied timestamp groups: 1" in headline(report)
    page = render_html(report, "2026-12-08 10:00 UTC")
    assert "<h2>Tied timestamps</h2>" in page
    assert "case C-1" in page
    assert "<li>Tied timestamps</li>" not in page
    assert "Value mismatches" in page


def test_a_flag_is_a_frozen_value() -> None:
    flag = DateFlag(location="a:b", path="x", value="1948-01-26", ts_quality="pre_2018")
    with pytest.raises(AttributeError):
        flag.value = "2026-01-01"  # type: ignore[misc]
    assert NearLink(left="a", right="b") == NearLink("a", "b")


def _ts_summary() -> TsSummary:
    return TsSummary(
        table="bpi_event",
        per_quality=(("FUTURE", 2), ("OK", 5), ("PRE_2018", 1), ("TIED", 2)),
        tie_groups=1,
        pre_2018_samples=(
            (
                "4500000001_00010.0003",
                "Create Purchase Order Item",
                "1948-01-26T23:59:00.000+01:00",
            ),
        ),
    )


def _empty_report(**extra: object) -> DqReport:
    return DqReport(
        sources=(),
        exact_groups=(),
        near_links=(),
        date_flags=(),
        dead_letters=(),
        **extra,  # type: ignore[arg-type]
    )


def test_render_ts_section() -> None:
    report = _empty_report(ts_summaries=(_ts_summary(),))
    page = render_html(report, "2026-12-13 10:00 UTC")
    assert "<h2>Event timestamps (typed stg)</h2>" in page
    assert "bpi_event" in page
    assert "1948-01-26T23:59:00.000+01:00" in page
    assert "Event timestamps (bpi_event): OK 5, PRE_2018 1, FUTURE 2, TIED 2, tie groups 1" in (
        headline(report)
    )


def test_render_reuse_section() -> None:
    report = _empty_report(
        reuse=(ReuseSummary(object_type="Invoice", ids_reused=41),), ts_summaries=()
    )
    page = render_html(report, "2026-12-13 10:00 UTC")
    assert "<h2>Simulated log: reused IDs</h2>" in page
    assert "<td>Invoice</td><td>41</td>" in page
    assert "Simulated log reused IDs (Invoice): 41" in headline(report)


def test_empty_summaries_render_nothing() -> None:
    report = _empty_report()
    page = render_html(report, "2026-12-13 10:00 UTC")
    assert "Event timestamps" not in page
    assert "reused IDs" not in page
    assert not [line for line in headline(report) if "timestamps" in line or "reused" in line]


class TypedDb:
    """Answers the typed-stg queries of load_input; the manifest queries get no rows."""

    def __init__(self, *, has_rows: bool) -> None:
        self.has_rows = has_rows
        self.reuse_patterns: list[tuple[object, ...]] = []

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        if "to_regclass" in sql:
            return [(True,)]
        if "SELECT EXISTS" in sql:
            return [(self.has_rows,)]
        if "GROUP BY ts_quality" in sql:
            return [("OK", 7), ("PRE_2018", 1)] if "stg.bpi_event" in sql else []
        if "count(DISTINCT tie_group)" in sql:
            return [(3,)]
        if "WHERE ts_quality = 'PRE_2018'" in sql:
            return [("4500000001_00010.0003", "Create Purchase Order Item", "1948-01-26")]
        if "HAVING" in sql:
            self.reuse_patterns.append(tuple(params))
            return [(41 if params[0] == "Invoice" else 0,)]
        return []


def test_load_input_fills_typed_summaries_when_the_tables_have_rows() -> None:
    db = TypedDb(has_rows=True)
    data = load_input(db)
    assert [t.table for t in data.ts_summaries] == ["bpi_event", "sim_event"]
    bpi = data.ts_summaries[0]
    assert bpi.per_quality == (("OK", 7), ("PRE_2018", 1))
    assert bpi.tie_groups == 3
    assert bpi.pre_2018_samples == (
        ("4500000001_00010.0003", "Create Purchase Order Item", "1948-01-26"),
    )
    assert ReuseSummary(object_type="Invoice", ids_reused=41) in data.reuse
    assert [p[0] for p in db.reuse_patterns] == [
        "Invoice",
        "Goods Receipt",
        "Payment",
        "Purchase Order",
    ]


def test_load_input_leaves_typed_summaries_empty_when_no_rows() -> None:
    data = load_input(TypedDb(has_rows=False))
    assert data.ts_summaries == ()
    assert data.reuse == ()
