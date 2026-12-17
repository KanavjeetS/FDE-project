"""The exception export (Phase 4, task 4.18; PHASE_4_PLAN sections 5.2 and 6.1 step 9).

One canonical JSON line per ont.exception row, joined to its detail, sorted by id (C collation) and
restricted to EXPORT_FIELDS. Nothing that changes between runs with the same data and clock is in a
line (no load ids, no run ids, no wall clock), so two runs write the same bytes (PHASE_4_PLAN L18).
The priority keeps its four decimal places; money() would cut it to two.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_logic.canon import canonical

Conn = psycopg.Connection[Any]
_PRIORITY_PLACES: Final = Decimal("0.0001")

EXPORT_FIELDS: Final[tuple[str, ...]] = (
    "id",
    "rule_id",
    "rule_version",
    "status",
    "severity",
    "subject_type",
    "subject_key",
    "item_id",
    "po_id",
    "supplier_id",
    "value_at_risk_eur",
    "reason",
    "features_sha256",
    "evidence_at",
    "priority",
    "recommended_action",
    "recommended_target",
)
# The SELECT lists the columns in EXPORT_FIELDS order.
_SQL: Final = (
    "SELECT e.id, e.rule_id, e.rule_version, e.status, e.severity, d.subject_type, e.subject_key, "
    "d.item_id, d.po_id, d.supplier_id, e.value_at_risk_eur, d.reason, d.features_sha256, "
    "d.evidence_at, d.priority, d.recommended_action, d.recommended_target "
    "FROM ont.exception AS e LEFT JOIN ops.exception_detail AS d ON d.exception_id = e.id "
    'ORDER BY e.id COLLATE "C"'
)


def _record(values: tuple[object, ...]) -> Mapping[str, object]:
    record: dict[str, object] = dict(zip(EXPORT_FIELDS, values, strict=True))
    priority = record["priority"]
    if priority is not None:
        record["priority"] = str(Decimal(str(priority)).quantize(_PRIORITY_PLACES))
    return record


def export(conn: Conn, path: Path) -> str:
    """Write every exception as one JSON line and return the SHA-256 of the bytes written."""
    lines = [canonical(_record(values)) + "\n" for values in conn.execute(_SQL).fetchall()]
    data = "".join(lines).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()
