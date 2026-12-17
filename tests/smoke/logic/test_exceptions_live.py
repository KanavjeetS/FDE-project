"""The exception writer on the scratch fixture (Phase 4, task 4.9; PHASE_4_PLAN sections 6.2, 8).

Live, CT_LOGIC_SCRATCH=1. Each test runs in the logic_conn transaction, which is rolled back at the
end, so the fixture's own rows are seen as they are at the start of every test. The fake Fired
objects below stand in for the rule engine's output on fixture subjects. Every apply is one run:
ops.exception_event has one row per (exception, run), so each apply gets its own logic_run row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from itertools import count
from typing import Any

import psycopg
import pytest

from ct_loader.upsert import hash_row
from ct_logic import config, exceptions, features, runlog
from ct_logic.canon import canonical, sha256_text
from ct_logic.exceptions import ExcCounts, select_winners
from ct_logic.types import Candidate, Decision, Fired, RuleId, RunContext

Conn = psycopg.Connection[tuple[object, ...]]
AS_OF = datetime(2018, 6, 30, 12, tzinfo=UTC)
_RUN_NUMBERS = count(1)
ALL_SCOPE: tuple[RuleId, ...] = ("R1", "R5", "DQ1")

R1_ID = "exc.r1.poi.bpi.R1-C"
R5_ID = "exc.r5.po.bpi.R5-E"
DQ1_A = "exc.dq1.inv.sim.FXI9.SIM-R1"
DQ1_B = "exc.dq1.inv.sim.FXI9.SIM-R2"


def _apply(
    conn: Conn,
    fired: list[Fired],
    scope: tuple[RuleId, ...] = ALL_SCOPE,
) -> dict[RuleId, ExcCounts]:
    """Start one logic run, then apply the winners of `fired` in that run."""
    run_id = f"logic-20261213T1200{next(_RUN_NUMBERS):02d}Z"
    _, activities = config.load()
    runlog.start(
        conn,
        run_id=run_id,
        as_of=AS_OF,
        engine="reference",
        rules={"R1": "R1-1+ab12cd34", "R5": "R5-1+ab12cd34", "DQ1": "DQ1-1+ab12cd34"},
        settings={"tolerance_cents": 100},
        fingerprint="ab" * 32,
        started_at=AS_OF,
    )
    ctx = RunContext(
        run_id=run_id,
        as_of=AS_OF,
        reference_time=AS_OF,
        tolerance_cents=100,
        dup_amount_rel=Decimal("0.005"),
        dup_window_days=30,
        dup_trigram_min=Decimal("0.8"),
        split_window_days=30,
        resolve_entities=True,
        activities=activities,
    )
    return exceptions.apply(
        conn,
        select_winners(fired),
        rules_in_scope=scope,
        ctx=ctx,
        classes=features.classes(conn),
        loaded_at=AS_OF,
    )


def _r1_fired() -> Fired:
    candidate = Candidate(
        rule_id="R1",
        subject_type="po_item",
        subject_key="poi.bpi.R1-C",
        item_id="poi.bpi.R1-C",
        po_id="po.bpi.R1-C",
        supplier_id="sup.bpi.S1",
        inputs={},
        features={"inv_sum_eur": Decimal("1500.00"), "receipt_eur": Decimal("1300.00")},
        feature_sources={
            "inv_sum_eur": ("invoice", "amount_eur"),
            "receipt_eur": ("goods_receipt", "value_eur"),
        },
        evidence={"invoice_ids": ["inv.bpi.R1-C.1"]},
        evidence_at=datetime(2018, 3, 6, 10, tzinfo=UTC),
        value_at_risk_eur=Decimal("200.00"),
        recommended_action="HoldInvoice",
        recommended_target="inv.bpi.R1-C.1",
    )
    return Fired(
        candidate=candidate,
        decision=Decision(fire=True, severity="MEDIUM", reason="GAP"),
        rule_version="R1-1+ab12cd34",
    )


def _r5_fired(approval_source: tuple[str, str] = ("employee", "approval_limit_eur")) -> Fired:
    candidate = Candidate(
        rule_id="R5",
        subject_type="purchase_order",
        subject_key="po.bpi.R5-E",
        item_id=None,
        po_id="po.bpi.R5-E",
        supplier_id="sup.bpi.S1",
        inputs={},
        features={
            "approval_limit_eur": Decimal("10000.00"),
            "grand_total_eur": Decimal("25000.00"),
        },
        feature_sources={
            "approval_limit_eur": approval_source,
            "grand_total_eur": ("purchase_order", "grand_total_eur"),
        },
        evidence={},
        evidence_at=datetime(2018, 3, 15, 10, tzinfo=UTC),
        value_at_risk_eur=Decimal("15000.00"),
        recommended_action="ApprovePurchaseOrder",
        recommended_target="po.bpi.R5-E",
    )
    return Fired(
        candidate=candidate,
        decision=Decision(fire=True, severity="HIGH", reason="OVER_LIMIT"),
        rule_version="R5-1+ab12cd34",
    )


def _dq1_fired(invoice_id: str, value: str) -> Fired:
    candidate = Candidate(
        rule_id="DQ1",
        subject_type="invoice",
        subject_key=invoice_id,
        item_id=None,
        po_id=None,
        supplier_id=None,
        inputs={},
        features={"shared_source_id": "FXI9"},
        feature_sources={"shared_source_id": ("invoice", "supplier_invoice_no")},
        evidence={"sim_invoice_id": invoice_id},
        evidence_at=None,
        value_at_risk_eur=Decimal(value),
        recommended_action=None,
        recommended_target=None,
    )
    return Fired(
        candidate=candidate,
        decision=Decision(fire=True, severity="MEDIUM", reason="REUSED_SOURCE_ID"),
        rule_version="DQ1-1+ab12cd34",
    )


def _row(conn: Conn, table: str, key_column: str, key: str) -> dict[str, Any]:
    cursor = conn.execute(f"SELECT * FROM {table} WHERE {key_column} = %s", (key,))  # noqa: S608
    found = cursor.fetchone()
    assert found is not None, f"no row in {table} for {key}"
    names = [column.name for column in cursor.description or []]
    return dict(zip(names, found, strict=True))


def _exception(conn: Conn, exception_id: str) -> dict[str, Any]:
    return _row(conn, "ont.exception", "id", exception_id)


def _detail(conn: Conn, exception_id: str) -> dict[str, Any]:
    return _row(conn, "ops.exception_detail", "exception_id", exception_id)


def _events(conn: Conn, exception_id: str) -> list[str]:
    rows = conn.execute(
        'SELECT kind FROM ops.exception_event WHERE exception_id = %s ORDER BY run_id COLLATE "C"',
        (exception_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def test_first_apply_opens_new_rows_and_adopts_the_loader_rows(logic_conn: Conn) -> None:
    counts = _apply(
        logic_conn,
        [
            _r1_fired(),
            _r5_fired(),
            _dq1_fired("inv.sim.FXI9.SIM-R1", "500.00"),
            _dq1_fired("inv.sim.FXI9.SIM-R2", "520.00"),
        ],
    )
    assert counts["R1"] == ExcCounts(
        fired=1, opened=1, updated=0, resolved=0, reopened=0, unchanged=0
    )
    assert counts["R5"].opened == 1
    assert counts["DQ1"] == ExcCounts(
        fired=2, opened=0, updated=2, resolved=0, reopened=0, unchanged=0
    )

    row = _exception(logic_conn, R1_ID)
    assert row["_src_system"] == "ct"
    assert row["_src_record_id"] == "R1.poi.bpi.R1-C"
    assert row["status"] == "OPEN"
    assert row["po_item_id"] == "poi.bpi.R1-C"
    assert row["_ont_hash"] == hash_row("Exception", row)
    assert _events(logic_conn, R1_ID) == ["OPENED"]

    adopted = _exception(logic_conn, DQ1_A)
    assert adopted["rule_version"] == "DQ1-1+ab12cd34"
    assert adopted["status"] == "OPEN"
    assert _events(logic_conn, DQ1_A) == ["UPDATED"]


def test_second_identical_apply_changes_nothing(logic_conn: Conn) -> None:
    fired = [_r1_fired(), _r5_fired()]
    _apply(logic_conn, fired)
    counts = _apply(logic_conn, fired, scope=("R1", "R5"))
    assert counts["R1"] == ExcCounts(
        fired=1, opened=0, updated=0, resolved=0, reopened=0, unchanged=1
    )
    assert counts["R5"] == ExcCounts(
        fired=1, opened=0, updated=0, resolved=0, reopened=0, unchanged=1
    )


def test_dropping_a_row_resolves_it_and_adding_it_back_reopens_it(logic_conn: Conn) -> None:
    _apply(logic_conn, [_r1_fired()], scope=("R1",))
    counts = _apply(logic_conn, [], scope=("R1",))
    assert counts["R1"].resolved == 1
    assert _exception(logic_conn, R1_ID)["status"] == "RESOLVED"
    detail = _detail(logic_conn, R1_ID)
    assert detail["resolved_by"] == "engine"
    assert detail["resolved_as_of"] == AS_OF

    counts = _apply(logic_conn, [_r1_fired()], scope=("R1",))
    assert counts["R1"].reopened == 1
    assert _exception(logic_conn, R1_ID)["status"] == "OPEN"
    detail = _detail(logic_conn, R1_ID)
    assert detail["resolved_by"] is None
    assert detail["resolved_as_of"] is None
    assert _events(logic_conn, R1_ID) == ["OPENED", "RESOLVED", "REOPENED"]


def test_a_row_dismissed_by_the_owner_stays_dismissed(logic_conn: Conn) -> None:
    _apply(logic_conn, [_r1_fired()], scope=("R1",))
    # The owner's change, made on this same transaction: the logic role may update ont.exception.
    logic_conn.execute("UPDATE ont.exception SET status = 'DISMISSED' WHERE id = %s", (R1_ID,))

    counts = _apply(logic_conn, [_r1_fired()], scope=("R1",))
    assert counts["R1"].fired == 1
    assert counts["R1"].updated == 0
    assert _exception(logic_conn, R1_ID)["status"] == "DISMISSED"

    counts = _apply(logic_conn, [], scope=("R1",))
    assert counts["R1"].resolved == 0
    assert _exception(logic_conn, R1_ID)["status"] == "DISMISSED"


def test_the_detail_records_the_classes_and_relies_on_synthetic(logic_conn: Conn) -> None:
    _apply(logic_conn, [_r5_fired(), _r1_fired()])
    r5 = _detail(logic_conn, R5_ID)
    assert r5["feature_classes"]["approval_limit_eur"] == "synthetic"
    assert r5["relies_on_synthetic"] is True
    assert r5["features_sha256"] == sha256_text(canonical(_r5_fired().candidate.features))
    r1 = _detail(logic_conn, R1_ID)
    assert r1["feature_classes"] == {"inv_sum_eur": "observed", "receipt_eur": "observed"}
    assert r1["relies_on_synthetic"] is False
    assert r1["recommended_action"] == "HoldInvoice"


def test_one_event_row_per_transition(logic_conn: Conn) -> None:
    _apply(logic_conn, [_r1_fired(), _r5_fired()])
    cursor = logic_conn.execute(
        "SELECT count(*) FROM ops.exception_event WHERE exception_id IN (%s, %s)", (R1_ID, R5_ID)
    )
    found = cursor.fetchone()
    assert found is not None and found[0] == 2


def test_a_feature_source_with_no_catalog_row_is_an_error(logic_conn: Conn) -> None:
    with pytest.raises(ValueError, match=r"employee.no_such_column"):
        _apply(logic_conn, [_r5_fired(("employee", "no_such_column"))], scope=("R5",))
