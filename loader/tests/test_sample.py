"""Unit tests of the sampler (Phase 3, task 3.17; spec section 5.2). No database: the population
and facts queries are checked with a fake connection, and the statements run in the live smoke test
(tests/smoke/test_sample_live.py).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_loader import sample
from ct_loader.runlog import TableCounts
from ct_loader.sample import (
    UNSPECIFIED,
    GrFact,
    InvFact,
    ItemFact,
    PayFact,
    PoFacts,
    PoRow,
    SampleError,
    Stratum,
    allocate,
    build_manifest,
    evaluate_po,
    load_facts,
    population,
    read_forced,
    render,
    select,
    write_outputs,
)
from ct_loader.settings import RuleSettings

CUTOVER = datetime(2018, 11, 1, tzinfo=UTC)
CREATED = datetime(2018, 5, 10, 9, 0, tzinfo=UTC)
SEED_A = "20261213"
SEED_B = "20261214"
THREE_WAY = "THREE_WAY_INV_AFTER_GR"
TWO_WAY = "TWO_WAY"


def _settings() -> RuleSettings:
    return RuleSettings(
        company="companyID_0000",
        cutover=CUTOVER,
        tolerance_eur=Decimal("1.00"),
        dup_amount_rel=Decimal("0.005"),
        dup_window_days=30,
        dup_trigram_min=Decimal("0.8"),
        split_window_days=7,
    )


def _po(key: str = "po.bpi.1", **overrides: Any) -> PoRow:
    args: dict[str, Any] = {
        "key": key,
        "document_no": "4500001",
        "flow": THREE_WAY,
        "spend": "SPEND-A",
        "items": 1,
        "created_at": CREATED,
    }
    args.update(overrides)
    return PoRow(**args)


def _facts(**overrides: Any) -> PoFacts:
    """One item, one goods receipt, one invoice, one payment: every document in its window."""
    base: dict[str, Any] = {
        "items": (ItemFact(id="poi.bpi.1", flow=THREE_WAY, quantity=4),),
        "grs": (
            GrFact(
                key="gr.bpi.e1",
                item_id="poi.bpi.1",
                event_id="e1",
                posted_at=CREATED + timedelta(days=2),
                ts_quality="OK",
                quantity=4,
            ),
        ),
        "invs": (
            InvFact(
                key="inv.bpi.e2",
                item_id="poi.bpi.1",
                event_id="e2",
                posted_at=CREATED + timedelta(days=5),
                ts_quality="OK",
                status="SUBMITTED",
                amount=Decimal("100.00"),
            ),
        ),
        "pays": (
            PayFact(
                key="pay.bpi.e3",
                invoice_key="inv.bpi.e2",
                event_id="e3",
                cleared_at=CREATED + timedelta(days=30),
                ts_quality="OK",
                amount=Decimal("100.00"),
            ),
        ),
    }
    base.update(overrides)
    return PoFacts(**base)


# -- allocation ------------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [0, 1, 7, 500, 1500, 39999])
def test_largest_remainder_sums_to_n(n: int) -> None:
    strata: dict[Stratum, int] = {
        ("A", "x"): 9000,
        ("B", "x"): 7001,
        ("C", "y"): 5555,
        ("D", "z"): 18444,
    }
    picks = allocate(strata, n, {})
    assert sum(picks.values()) == n
    assert set(picks) == set(strata)


def test_remainder_ties_go_to_the_smallest_stratum_key() -> None:
    picks = allocate({("a", ""): 1, ("b", ""): 1, ("c", ""): 1}, 2, {})
    assert picks == {("a", ""): 1, ("b", ""): 1, ("c", ""): 0}


def test_allocation_rejects_a_size_above_the_population() -> None:
    with pytest.raises(SampleError):
        allocate({("a", ""): 3}, 4, {})


def test_allocation_of_an_empty_population_is_zero_only() -> None:
    assert allocate({}, 0, {}) == {}
    with pytest.raises(SampleError):
        allocate({}, 1, {})


def test_forced_above_a_quota_reduces_other_strata_and_total_is_n() -> None:
    strata: dict[Stratum, int] = {("a", ""): 10, ("b", ""): 90}
    picks = allocate(strata, 10, {("a", ""): 5})
    assert picks[("a", "")] == 0
    assert picks[("b", "")] == 5
    assert sum(picks.values()) + 5 == 10


def test_forced_larger_than_the_size_is_refused() -> None:
    with pytest.raises(SampleError):
        allocate({("a", ""): 10, ("b", ""): 10}, 3, {("a", ""): 4})


# -- selection -------------------------------------------------------------------------------------


def _synthetic_population() -> list[PoRow]:
    """40,000 POs in 8 strata of unequal size, so the shares are not trivially equal."""
    sizes = [9000, 7000, 6000, 5000, 4000, 3000, 4000, 2000]
    rows: list[PoRow] = []
    for index, size in enumerate(sizes):
        flow = f"FLOW_{index % 4}"
        spend = f"SPEND_{index // 4}"
        for j in range(size):
            rows.append(
                PoRow(
                    key=f"po.bpi.{index:02d}{j:06d}",
                    document_no=str(index * 100000 + j),
                    flow=flow,
                    spend=spend,
                    items=1,
                    created_at=CREATED,
                )
            )
    return rows


def test_forced_pos_are_included_and_the_total_is_n() -> None:
    pop = _synthetic_population()
    forced = frozenset({pop[0].key, pop[-1].key, pop[20000].key})
    chosen = select(pop, SEED_A, 1500, forced)
    keys = {row.key for row in chosen}
    assert len(chosen) == 1500
    assert forced <= keys


def test_forced_above_a_quota_keeps_the_total_at_n() -> None:
    pop = [_po(f"po.bpi.{i:03d}", flow="A", spend="x") for i in range(20)]
    pop += [_po(f"po.bpi.b{i:03d}", flow="B", spend="x") for i in range(80)]
    forced = frozenset(row.key for row in pop[:6])
    chosen = select(pop, SEED_A, 10, forced)
    assert len(chosen) == 10
    assert forced <= {row.key for row in chosen}


def test_forced_outside_the_population_is_refused_with_the_count() -> None:
    pop = [_po("po.bpi.1")]
    with pytest.raises(sample.ForcedOutsideError) as caught:
        select(pop, SEED_A, 1, frozenset({"po.bpi.1", "po.bpi.x", "po.bpi.y"}))
    assert caught.value.exit_code == 3
    assert caught.value.count == 2


def test_same_inputs_give_identical_output_bytes() -> None:
    pop = _synthetic_population()
    forced = frozenset({pop[5].key})
    first = render(
        select(pop, SEED_A, 1500, forced), len(pop), _counts(pop), {}, _settings(), SEED_A
    )
    second = render(
        select(pop, SEED_A, 1500, forced), len(pop), _counts(pop), {}, _settings(), SEED_A
    )
    assert first.jsonl == second.jsonl
    assert first.sha256 == second.sha256 == hashlib.sha256(first.jsonl).hexdigest()


def test_a_different_seed_gives_a_different_set() -> None:
    pop = _synthetic_population()
    set_a = {row.key for row in select(pop, SEED_A, 1500, frozenset())}
    set_b = {row.key for row in select(pop, SEED_B, 1500, frozenset())}
    assert set_a != set_b


def test_stratum_shares_are_within_one_point_of_the_population() -> None:
    pop = _synthetic_population()
    chosen = select(pop, SEED_A, 1500, frozenset())
    population_counts = Counter(row.stratum for row in pop)
    sample_counts = Counter(row.stratum for row in chosen)
    for stratum, count in population_counts.items():
        pop_share = count / len(pop)
        sample_share = sample_counts[stratum] / len(chosen)
        assert abs(sample_share - pop_share) <= 0.01


def test_draw_order_does_not_depend_on_population_order() -> None:
    pop = _synthetic_population()
    forward = select(pop, SEED_A, 300, frozenset())
    backward = select(list(reversed(pop)), SEED_A, 300, frozenset())
    assert [row.key for row in forward] == [row.key for row in backward]


def _counts(pop: list[PoRow]) -> dict[Stratum, int]:
    return dict(Counter(row.stratum for row in pop))


# -- window decisions per purchase order -----------------------------------------------------------


def test_a_complete_chain_is_expected_and_skips_nothing() -> None:
    evaluated = evaluate_po(_po(), _facts(), _settings())
    assert evaluated.expected == {"gr": 1, "inv_po": 1, "inv_no_po": 0, "pay": 1}
    assert evaluated.skipped == {"gr": {}, "inv": {}, "pay": {}}
    assert evaluated.open_po is False
    assert evaluated.unpaid_invoices == 0


def test_a_goods_receipt_with_bad_quality_is_skipped_as_bad_ts() -> None:
    grs = (GrFact("gr.bpi.e1", "poi.bpi.1", "e1", CREATED + timedelta(days=2), "DATE", 4),)
    evaluated = evaluate_po(_po(), _facts(grs=grs), _settings())
    assert evaluated.expected["gr"] == 0
    assert evaluated.skipped["gr"] == {"bad_ts": 1}


def test_a_receipt_before_the_order_date_is_before_po() -> None:
    grs = (GrFact("gr.bpi.e1", "poi.bpi.1", "e1", CREATED - timedelta(days=1), "OK", 4),)
    evaluated = evaluate_po(_po(), _facts(grs=grs), _settings())
    assert evaluated.skipped["gr"] == {"before_po": 1}


def test_a_receipt_without_quantity_is_nonpositive() -> None:
    grs = (GrFact("gr.bpi.e1", "poi.bpi.1", "e1", CREATED + timedelta(days=2), "OK", None),)
    evaluated = evaluate_po(_po(), _facts(grs=grs), _settings())
    assert evaluated.skipped["gr"] == {"nonpositive": 1}


def test_a_receipt_after_cutover_marks_a_three_way_item_open() -> None:
    late = CUTOVER + timedelta(days=3)
    grs = (GrFact("gr.bpi.e1", "poi.bpi.1", "e1", late, "OK", 4),)
    evaluated = evaluate_po(_po(), _facts(grs=grs), _settings())
    assert evaluated.skipped["gr"] == {"after_cutover": 1}
    assert evaluated.open_po is True


def test_a_missing_receipt_marks_a_three_way_item_open_but_a_two_way_item_is_not() -> None:
    no_gr = _facts(grs=())
    assert evaluate_po(_po(), no_gr, _settings()).open_po is True
    two_way = _facts(grs=(), items=(ItemFact(id="poi.bpi.1", flow=TWO_WAY, quantity=4),))
    assert evaluate_po(_po(flow=TWO_WAY), two_way, _settings()).open_po is False


def test_an_invoice_dated_before_the_order_has_no_po_link() -> None:
    invs = (
        InvFact(
            "inv.bpi.e2",
            "poi.bpi.1",
            "e2",
            CREATED - timedelta(days=1),
            "OK",
            "SUBMITTED",
            Decimal("100.00"),
        ),
    )
    pays = (
        PayFact(
            "pay.bpi.e3", "inv.bpi.e2", "e3", CREATED + timedelta(days=30), "OK", Decimal("100.00")
        ),
    )
    evaluated = evaluate_po(_po(), _facts(invs=invs, pays=pays), _settings())
    assert evaluated.expected["inv_no_po"] == 1
    assert evaluated.expected["inv_po"] == 0


def test_a_cancelled_invoice_is_skipped_and_its_payment_has_no_parent() -> None:
    invs = (
        InvFact(
            "inv.bpi.e2",
            "poi.bpi.1",
            "e2",
            CREATED + timedelta(days=5),
            "OK",
            "CANCELLED",
            Decimal("100.00"),
        ),
    )
    evaluated = evaluate_po(_po(), _facts(invs=invs), _settings())
    assert evaluated.skipped["inv"] == {"cancelled": 1}
    assert evaluated.skipped["pay"] == {"parent_skipped": 1}


def test_an_invoice_for_an_unknown_item_is_nonpositive() -> None:
    evaluated = evaluate_po(_po(), _facts(items=()), _settings())
    assert evaluated.skipped["inv"] == {"nonpositive": 1}


def test_an_invoice_with_zero_amount_is_nonpositive() -> None:
    invs = (
        InvFact(
            "inv.bpi.e2",
            "poi.bpi.1",
            "e2",
            CREATED + timedelta(days=5),
            "OK",
            "SUBMITTED",
            Decimal("0.00"),
        ),
    )
    evaluated = evaluate_po(_po(), _facts(invs=invs), _settings())
    assert evaluated.skipped["inv"] == {"nonpositive": 1}


def test_payments_are_capped_at_the_remaining_amount_and_extra_is_overpaid() -> None:
    pays = (
        PayFact(
            "pay.bpi.e3", "inv.bpi.e2", "e3", CREATED + timedelta(days=30), "OK", Decimal("60.00")
        ),
        PayFact(
            "pay.bpi.e4", "inv.bpi.e2", "e4", CREATED + timedelta(days=31), "OK", Decimal("60.00")
        ),
        PayFact(
            "pay.bpi.e5", "inv.bpi.e2", "e5", CREATED + timedelta(days=32), "OK", Decimal("1.00")
        ),
    )
    evaluated = evaluate_po(_po(), _facts(pays=pays), _settings())
    assert evaluated.expected["pay"] == 2
    assert evaluated.skipped["pay"] == {"overpaid": 1}


def test_a_payment_after_cutover_leaves_the_invoice_unpaid() -> None:
    pays = (
        PayFact(
            "pay.bpi.e3", "inv.bpi.e2", "e3", CUTOVER + timedelta(days=1), "OK", Decimal("100.00")
        ),
    )
    evaluated = evaluate_po(_po(), _facts(pays=pays), _settings())
    assert evaluated.skipped["pay"] == {"after_cutover": 1}
    assert evaluated.unpaid_invoices == 1


def test_an_invoice_with_no_payment_is_unpaid() -> None:
    evaluated = evaluate_po(_po(), _facts(pays=()), _settings())
    assert evaluated.unpaid_invoices == 1


def test_a_payment_for_an_unknown_invoice_has_no_parent() -> None:
    pays = (
        PayFact(
            "pay.bpi.e9", "inv.bpi.zzz", "e9", CREATED + timedelta(days=30), "OK", Decimal("1.00")
        ),
    )
    evaluated = evaluate_po(_po(), _facts(pays=pays), _settings())
    assert evaluated.skipped["pay"] == {"parent_skipped": 1}


def test_a_payment_before_its_invoice_is_before_po() -> None:
    pays = (
        PayFact(
            "pay.bpi.e3", "inv.bpi.e2", "e3", CREATED + timedelta(days=1), "OK", Decimal("100.00")
        ),
    )
    evaluated = evaluate_po(_po(), _facts(pays=pays), _settings())
    assert evaluated.skipped["pay"] == {"before_po": 1}


# -- manifest --------------------------------------------------------------------------------------


def test_manifest_line_has_the_spec_fields_and_no_forced_marker() -> None:
    pos = [_po("po.bpi.1")]
    lines = build_manifest(pos, {"po.bpi.1": _facts()}, _settings())
    assert set(lines[0]) == {
        "created_at",
        "document_no",
        "expected",
        "flow",
        "items",
        "po",
        "skipped",
        "spend",
    }
    assert lines[0]["created_at"] == "2018-05-10T09:00:00Z"
    assert "forced" not in lines[0]


def test_manifest_of_a_po_without_facts_has_zero_expectations() -> None:
    lines = build_manifest([_po("po.bpi.9")], {}, _settings())
    assert lines[0]["expected"] == {"gr": 0, "inv_po": 0, "inv_no_po": 0, "pay": 0}


def test_render_summary_counts_the_live_window_over_the_sample() -> None:
    open_po = _po("po.bpi.1")
    facts = {"po.bpi.1": _facts(grs=())}
    pop = [open_po]
    rendered = render(pop, 1, _counts(pop), facts, _settings(), SEED_A)
    assert rendered.summary["live_window"] == {"open_pos": 1, "unpaid_invoices": 0}
    assert rendered.summary["population"] == 1
    assert rendered.summary["items"] == 1
    assert rendered.summary["strata"] == [
        {"flow": THREE_WAY, "spend": "SPEND-A", "population": 1, "sample": 1}
    ]
    assert "forced" not in rendered.jsonl.decode("utf-8")


def test_each_jsonl_line_is_sorted_by_key_and_compact() -> None:
    pop = [_po("po.bpi.2"), _po("po.bpi.1")]
    rendered = render(pop, 2, _counts(pop), {}, _settings(), SEED_A)
    lines = rendered.jsonl.decode("utf-8").splitlines()
    assert [line.split('"po":"')[1].split('"')[0] for line in lines] == ["po.bpi.1", "po.bpi.2"]
    assert all(": " not in line for line in lines)


# -- population ------------------------------------------------------------------------------------


class FakeResult:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows
        self.rowcount = 1

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class FakeConn:
    """Answers each execute() with the next scripted result set and records the statements."""

    def __init__(self, results: list[list[tuple[object, ...]]] | None = None) -> None:
        self._results = list(results or [])
        self.statements: list[str] = []
        self.commits = 0

    def execute(self, sql: str, params: object = None) -> FakeResult:
        self.statements.append(sql)
        rows = self._results.pop(0) if self._results else []
        return FakeResult(rows)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _pop_row(
    po: str, item: str, flow: str, spend: str | None, quantity: int | None, net: str
) -> tuple[object, ...]:
    return (po, f"doc-{po}", item, flow, spend, quantity, Decimal(net))


def _created_row(po: str, when: datetime, quality: str = "OK") -> tuple[object, ...]:
    return (po, when, quality)


def test_population_applies_every_exclusion_and_the_dominant_flow() -> None:
    pop_rows = [
        # included: dominant flow TWO_WAY (2 items), CONSIGNMENT (1) loses; spend of lowest id
        _pop_row("po.A", "poi.A.2", TWO_WAY, "X", 1, "10.00"),
        _pop_row("po.A", "poi.A.1", TWO_WAY, "W", 1, "10.00"),
        _pop_row("po.A", "poi.A.3", "CONSIGNMENT", "Z", 1, "10.00"),
        # excluded: an item without quantity
        _pop_row("po.B", "poi.B.1", TWO_WAY, "X", None, "10.00"),
        # excluded: an item with value 0
        _pop_row("po.C", "poi.C.1", TWO_WAY, "X", 1, "0.00"),
        # excluded: no create event
        _pop_row("po.D", "poi.D.1", TWO_WAY, "X", 1, "10.00"),
        # excluded: before 2018
        _pop_row("po.E", "poi.E.1", TWO_WAY, "X", 1, "10.00"),
        # excluded: at the cutover instant
        _pop_row("po.F", "poi.F.1", TWO_WAY, "X", 1, "10.00"),
        # excluded: bad timestamp quality
        _pop_row("po.G", "poi.G.1", TWO_WAY, "X", 1, "10.00"),
        # included: no spend area on the lowest item gives UNSPECIFIED; tie of flows -> smallest
        _pop_row("po.H", "poi.H.1", "CONSIGNMENT", None, 1, "5.00"),
        _pop_row("po.H", "poi.H.2", TWO_WAY, "Q", 1, "5.00"),
    ]
    created = [
        _created_row("po.A", CREATED),
        _created_row("po.B", CREATED),
        _created_row("po.C", CREATED),
        _created_row("po.E", datetime(2017, 12, 31, tzinfo=UTC)),
        _created_row("po.F", CUTOVER),
        _created_row("po.G", CREATED, "TIED"),
        _created_row("po.H", CREATED),
    ]
    conn = FakeConn([pop_rows, created])
    rows = population(conn, _settings())  # type: ignore[arg-type]
    by_key = {row.key: row for row in rows}
    assert set(by_key) == {"po.A", "po.H"}
    assert by_key["po.A"].flow == TWO_WAY
    assert by_key["po.A"].spend == "W"
    assert by_key["po.A"].items == 3
    assert by_key["po.H"].flow == "CONSIGNMENT"
    assert by_key["po.H"].spend == UNSPECIFIED
    assert len(conn.statements) == 2


def test_facts_are_grouped_per_purchase_order() -> None:
    conn = FakeConn(
        [
            [("po.A", "poi.A.1", THREE_WAY, 4)],
            [("po.A", "gr.bpi.e1", "poi.A.1", "e1", CREATED, 4, "OK")],
            [("po.A", "inv.bpi.e2", "poi.A.1", "e2", CREATED, "SUBMITTED", Decimal("9.00"), "OK")],
            [("po.A", "inv.bpi.e2", "pay.bpi.e3", "e3", CREATED, Decimal("9.00"), "OK")],
        ]
    )
    facts = load_facts(conn, [_po("po.A")])  # type: ignore[arg-type]
    assert set(facts) == {"po.A"}
    assert facts["po.A"].items[0].quantity == 4
    assert facts["po.A"].grs[0].event_id == "e1"
    assert facts["po.A"].invs[0].status == "SUBMITTED"
    assert facts["po.A"].pays[0].invoice_key == "inv.bpi.e2"
    assert len(conn.statements) == 4


def test_facts_of_an_unknown_po_are_empty() -> None:
    conn = FakeConn([[], [], [], []])
    facts = load_facts(conn, [_po("po.Z")])  # type: ignore[arg-type]
    assert facts == {}


# -- forced file and outputs -----------------------------------------------------------------------


def test_population_keeps_a_zero_value_consignment_line() -> None:
    """Consignment lines are valued at zero until consumed; other flows need a value (ADR-17)."""
    pop_rows = [
        _pop_row("po.K", "poi.K.1", "CONSIGNMENT", "X", 1, "0.00"),
        _pop_row("po.L", "poi.L.1", "CONSIGNMENT", "X", 1, "-1.00"),
    ]
    created = [_created_row("po.K", CREATED), _created_row("po.L", CREATED)]
    rows = population(FakeConn([pop_rows, created]), _settings())  # type: ignore[arg-type]
    assert [row.key for row in rows] == ["po.K"]


def test_population_also_reads_forced_pos_of_another_company() -> None:
    """Two-way-match orders exist only outside the configured company, so a forced PO is read
    whatever its company (ADR-17); the random draw still comes from the configured company."""
    seen: list[object] = []

    class RecordingConn(FakeConn):
        def execute(self, sql: str, params: object = None) -> FakeResult:
            seen.append(params)
            return super().execute(sql, params)

    conn = RecordingConn([[], []])
    population(conn, _settings(), frozenset({"po.bpi.2", "po.bpi.1"}))  # type: ignore[arg-type]

    expected = {"company": _settings().company, "forced": ["po.bpi.1", "po.bpi.2"]}
    assert seen == [expected, expected]
    assert all("po.id = ANY(%(forced)s)" in statement for statement in conn.statements)


def test_read_forced_checks_the_sidecar_hash(tmp_path: Path) -> None:
    forced = tmp_path / "plant_force.txt"
    forced.write_text("po.bpi.1\npo.bpi.2\n", encoding="utf-8")
    digest = hashlib.sha256(forced.read_bytes()).hexdigest()
    sidecar = tmp_path / "plant_force.sha256"
    sidecar.write_text(f"{digest}  plant_force.txt\n", encoding="utf-8")
    assert read_forced(forced, sidecar) == frozenset({"po.bpi.1", "po.bpi.2"})


def test_read_forced_refuses_a_changed_file(tmp_path: Path) -> None:
    forced = tmp_path / "plant_force.txt"
    forced.write_text("po.bpi.1\n", encoding="utf-8")
    sidecar = tmp_path / "plant_force.sha256"
    sidecar.write_text("0" * 64 + "  plant_force.txt\n", encoding="utf-8")
    with pytest.raises(SampleError) as caught:
        read_forced(forced, sidecar)
    assert caught.value.exit_code == 2


def test_read_forced_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SampleError) as caught:
        read_forced(tmp_path / "plant_force.txt", tmp_path / "plant_force.sha256")
    assert caught.value.exit_code == 2


def test_write_outputs_reports_inserted_then_unchanged_then_updated(tmp_path: Path) -> None:
    pop = [_po("po.bpi.1")]
    rendered = render(pop, 1, _counts(pop), {}, _settings(), SEED_A)
    first = write_outputs(tmp_path, rendered)
    assert first == TableCounts(inserted=1, updated=0, unchanged=0)
    again = write_outputs(tmp_path, rendered)
    assert again == TableCounts(inserted=0, updated=0, unchanged=1)
    other = render([_po("po.bpi.2")], 1, _counts(pop), {}, _settings(), SEED_A)
    changed = write_outputs(tmp_path, other)
    assert changed == TableCounts(inserted=0, updated=1, unchanged=0)
    assert (tmp_path / "sample.sha256").read_text(encoding="utf-8").startswith(other.sha256)
    summary = (tmp_path / "sample_summary.json").read_text(encoding="utf-8")
    assert '"version": "1"' in summary
    assert SEED_A not in summary


# -- command line ----------------------------------------------------------------------------------


def _main_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pop: list[PoRow]) -> None:
    monkeypatch.setattr(sample, "WORK_DIR", tmp_path)
    monkeypatch.setattr(sample, "connect_loader", lambda: FakeConn())
    monkeypatch.setattr(sample, "population", lambda conn, settings, forced=frozenset(): pop)
    monkeypatch.setattr(sample, "load_facts", lambda conn, pos: {})


def test_main_without_the_forced_file_exits_2_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _main_setup(monkeypatch, tmp_path, [_po("po.bpi.1")])
    assert sample.main(["--size", "1"]) == 2
    assert not (tmp_path / "sample.jsonl").exists()


def test_main_with_no_force_writes_the_three_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _main_setup(monkeypatch, tmp_path, [_po("po.bpi.1"), _po("po.bpi.2")])
    assert sample.main(["--size", "2", "--no-force", "--seed", SEED_A]) == 0
    assert (tmp_path / "sample.jsonl").exists()
    assert (tmp_path / "sample.sha256").exists()
    assert (tmp_path / "sample_summary.json").exists()


def test_same_timestamp_runs_get_distinct_receipts_for_identical_sample(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # ops.load_run's real PK is (load_id), not (load_id, started_at).
    import sqlite3

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return CREATED

    _main_setup(monkeypatch, tmp_path, [_po("po.bpi.1"), _po("po.bpi.2")])
    monkeypatch.setattr(sample, "datetime", FrozenClock)
    journal = sqlite3.connect(":memory:")
    try:
        journal.execute("CREATE TABLE receipt (load_id TEXT PRIMARY KEY, digest TEXT)")

        def start(conn: object, *, load_id: str, file_sha256: str, **kwargs: object) -> None:
            journal.execute("INSERT INTO receipt VALUES (?, ?)", (load_id, file_sha256))

        monkeypatch.setattr(sample.runlog, "start", start)
        for _ in range(2):
            assert sample.main(["--size", "2", "--no-force", "--seed", SEED_A]) == 0
        assert journal.execute(
            "SELECT count(*), count(DISTINCT digest) FROM receipt"
        ).fetchone() == (2, 1)
        assert journal.execute("SELECT digest FROM receipt LIMIT 1").fetchone() == (
            hashlib.sha256((tmp_path / "sample.jsonl").read_bytes()).hexdigest(),
        )
    finally:
        journal.close()


def test_main_exits_3_when_a_forced_po_is_outside_the_population(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _main_setup(monkeypatch, tmp_path, [_po("po.bpi.1")])
    forced = tmp_path / "plant_force.txt"
    forced.write_text("po.bpi.404\n", encoding="utf-8")
    digest = hashlib.sha256(forced.read_bytes()).hexdigest()
    (tmp_path / "plant_force.sha256").write_text(f"{digest}  plant_force.txt\n", encoding="utf-8")
    assert sample.main(["--size", "1"]) == 3


def test_main_refuses_a_size_above_the_population(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _main_setup(monkeypatch, tmp_path, [_po("po.bpi.1")])
    assert sample.main(["--size", "5", "--no-force"]) == 2


def test_the_seed_default_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CT_SAMPLE_SEED", "777")
    assert sample.default_seed() == "777"
    monkeypatch.delenv("CT_SAMPLE_SEED")
    assert sample.default_seed() == "20261213"


def test_date_helper_is_utc_day() -> None:
    assert sample.utc_day(CREATED) == date(2018, 5, 10)


def test_module_runs_main_when_started_with_python_dash_m() -> None:
    """`make sample` runs the module with python -m: it must call main, not import only."""
    source = Path(sample.__file__).read_text()
    assert source.rstrip().endswith('if __name__ == "__main__":\n    raise SystemExit(main())')
