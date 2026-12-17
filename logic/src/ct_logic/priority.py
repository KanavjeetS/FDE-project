"""Exception priority (Phase 4, task 4.6; PHASE_4_PLAN L17).

    priority = value_at_risk x w_severity x w_rule x 0.5 ^ (age_days / half_life)

age_days = max(0, (reference_time - evidence_at) in days), where reference_time = least(as_of,
data_end). A missing value scores 0; a missing evidence time has no age. The result is rounded
half-up to four places. The table write (`update`) belongs to task 4.17 and is not built yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

import psycopg

from ct_logic.config import LogicConfig
from ct_logic.types import RunContext

_MICROSECONDS_PER_DAY: Final = 86_400_000_000
_QUANTUM: Final = Decimal("0.0001")
_ONE: Final = Decimal(1)
_HALF: Final = Decimal("0.5")


def priority(
    value: Decimal | None,
    severity: str,
    rule_id: str,
    evidence_at: datetime | None,
    reference_time: datetime,
    cfg: LogicConfig,
) -> Decimal:
    """The priority of one exception at `reference_time`."""
    if value is None:
        return Decimal("0.0000")
    if severity not in cfg.severity_weight:
        raise ValueError(f"unknown severity {severity!r}")
    severity_weight = cfg.severity_weight[severity]
    rule_weight = cfg.rule_weight.get(rule_id, _ONE)
    if evidence_at is None:
        age_days = Decimal(0)
    else:
        elapsed = (reference_time - evidence_at) // timedelta(microseconds=1)
        age_days = max(Decimal(0), Decimal(elapsed) / Decimal(_MICROSECONDS_PER_DAY))
    decay = _HALF ** (age_days / Decimal(cfg.decay_half_life_days))
    raw = value * severity_weight * rule_weight * decay
    return raw.quantize(_QUANTUM, rounding=ROUND_HALF_UP)


_ACTIVE_SQL: Final = (
    "SELECT d.exception_id, d.rule_id, d.evidence_at, d.priority, e.severity, e.value_at_risk_eur "
    "FROM ops.exception_detail AS d JOIN ont.exception AS e ON e.id = d.exception_id "
    "WHERE e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED') ORDER BY d.exception_id COLLATE \"C\""
)
_SET_SQL: Final = "UPDATE ops.exception_detail SET priority = %s WHERE exception_id = %s"
_REFRESH_SQL: Final = "REFRESH MATERIALIZED VIEW ops.inbox_po"


def update(
    conn: psycopg.Connection[tuple[object, ...]],
    ctx: RunContext,
    cfg: LogicConfig,
) -> int:
    """Recompute the priority of every active exception at ctx.reference_time, write the rows
    whose value changed, then refresh ops.inbox_po. Returns the number of rows changed. Does not
    commit."""
    changed = 0
    for exc_id, rule_id, evidence_at, stored, severity, value in conn.execute(
        _ACTIVE_SQL
    ).fetchall():
        fresh = priority(
            value,  # type: ignore[arg-type]  # Decimal or None
            str(severity),
            str(rule_id),
            evidence_at,  # type: ignore[arg-type]  # datetime or None
            ctx.reference_time,
            cfg,
        )
        if Decimal(str(stored)) != fresh:
            conn.execute(_SET_SQL, (fresh, exc_id))
            changed += 1
    conn.execute(_REFRESH_SQL)
    return changed
