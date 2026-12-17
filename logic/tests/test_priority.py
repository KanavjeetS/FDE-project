"""Exception priority (Phase 4, task 4.6; PHASE_4_PLAN L17, §7.1 4.6)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from ct_logic import config
from ct_logic import priority as prio

CFG, _ = config.load()
REF = datetime(2018, 6, 1, tzinfo=UTC)


def test_thirty_days_old_halves_a_high_exception() -> None:
    value = prio.priority(Decimal(1000), "HIGH", "R1", REF - timedelta(days=30), REF, CFG)
    assert value == Decimal("1500.0000")


def test_evidence_at_the_reference_time_has_no_decay() -> None:
    value = prio.priority(Decimal(1000), "HIGH", "R1", REF, REF, CFG)
    assert value == Decimal("3000.0000")


def test_evidence_after_the_reference_time_is_not_negative_age() -> None:
    value = prio.priority(Decimal(1000), "HIGH", "R1", REF + timedelta(days=5), REF, CFG)
    assert value == Decimal("3000.0000")


def test_missing_evidence_time_has_no_decay() -> None:
    value = prio.priority(Decimal(1000), "HIGH", "R1", None, REF, CFG)
    assert value == Decimal("3000.0000")


def test_dq1_is_weighted_down_by_its_rule_weight() -> None:
    value = prio.priority(Decimal(1000), "LOW", "DQ1", REF, REF, CFG)
    assert value == Decimal("100.0000")


def test_a_missing_value_scores_zero() -> None:
    value = prio.priority(None, "HIGH", "R1", REF, REF, CFG)
    assert value == Decimal("0.0000")


def test_medium_sixty_days_old_is_a_quarter() -> None:
    value = prio.priority(Decimal(100), "MEDIUM", "R1", REF - timedelta(days=60), REF, CFG)
    assert value == Decimal("50.0000")


def test_a_fractional_age_decays_by_the_exact_power() -> None:
    value = prio.priority(Decimal(1000), "HIGH", "R1", REF - timedelta(days=15), REF, CFG)
    assert value == Decimal("2121.3203")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(Decimal("0.00002"), Decimal("0.0001")), (Decimal("0.00001"), Decimal("0.0000"))],
)
def test_result_is_rounded_half_up_to_four_places(raw: Decimal, expected: Decimal) -> None:
    value = prio.priority(raw, "HIGH", "R1", REF, REF, CFG)
    assert value == expected


def test_an_unknown_severity_is_refused() -> None:
    with pytest.raises(ValueError, match="NONE"):
        prio.priority(Decimal(1000), "NONE", "R1", REF, REF, CFG)


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Conn:
    """Answers the SELECT with fixed rows and records every statement."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows
        self.statements: list[tuple[str, object]] = []

    def execute(self, sql: str, params: object = None) -> _Cursor:
        self.statements.append((sql, params))
        return _Cursor(self._rows if sql.startswith("SELECT") else [])


def test_update_writes_only_the_changed_priorities_and_refreshes_the_inbox() -> None:
    ctx = SimpleNamespace(reference_time=REF)
    rows: list[tuple[object, ...]] = [
        # R1 HIGH 1000, thirty days old: 1500.0000, stored 0.0000 -> changed
        ("exc.r1.a", "R1", REF - timedelta(days=30), Decimal("0.0000"), "HIGH", Decimal(1000)),
        # DQ1 LOW 1000 at the reference time: 100.0000, stored equal -> unchanged
        ("exc.dq1.b", "DQ1", REF, Decimal("100.0000"), "LOW", Decimal(1000)),
    ]
    conn = _Conn(rows)
    changed = prio.update(conn, ctx, CFG)  # type: ignore[arg-type]
    assert changed == 1
    writes = [(sql, params) for sql, params in conn.statements if sql.startswith("UPDATE")]
    assert writes == [
        (
            "UPDATE ops.exception_detail SET priority = %s WHERE exception_id = %s",
            (Decimal("1500.0000"), "exc.r1.a"),
        )
    ]
    assert conn.statements[-1][0] == "REFRESH MATERIALIZED VIEW ops.inbox_po"


def test_update_selects_only_the_active_statuses() -> None:
    conn = _Conn([])
    prio.update(conn, SimpleNamespace(reference_time=REF), CFG)  # type: ignore[arg-type]
    assert "('OPEN', 'ASSIGNED', 'SNOOZED')" in conn.statements[0][0]
