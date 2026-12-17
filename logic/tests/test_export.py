"""The exception export (PHASE_4_PLAN sections 5.2 and 6.1 step 9, task 4.18).

export() writes one canonical JSON line per row the SQL returns, with exactly EXPORT_FIELDS, in the
order of the SQL (ORDER BY id). The SHA-256 returned is that of the bytes written.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from ct_logic import export
from ct_logic.canon import canonical

FIRST: tuple[Any, ...] = (
    "exc.r1.poi.bpi.R1-C",
    "R1",
    "R1-1+abcdef12",
    "OPEN",
    "MEDIUM",
    "po_item",
    "poi.bpi.R1-C",
    "poi.bpi.R1-C",
    "po.bpi.R1-C",
    "sup.bpi.S1",
    Decimal("200.00"),
    "GAP",
    "a" * 64,
    datetime(2018, 3, 6, tzinfo=UTC),
    Decimal("1500.0000"),
    "HoldInvoice",
    "inv.bpi.X",
)
SECOND: tuple[Any, ...] = (
    "exc.dq1.dup",
    "DQ1",
    "DQ1-1+01bcc384",
    "RESOLVED",
    "LOW",
    None,
    None,
    None,
    None,
    None,
    None,
    "TS_TIED",
    "b" * 64,
    None,
    None,
    None,
    None,
)


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Conn:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    def execute(self, sql: str, params: object = None) -> _Result:
        self.statements.append(sql)
        return _Result(self.rows)


def test_export_fields_are_the_section_5_2_list() -> None:
    assert export.EXPORT_FIELDS == (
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


def test_export_writes_one_canonical_line_per_row_in_sql_order(tmp_path: Path) -> None:
    path = tmp_path / "out" / "exceptions.jsonl"
    conn = _Conn([FIRST, SECOND])
    sha = export.export(conn, path)  # type: ignore[arg-type]
    data = path.read_bytes()
    assert sha == hashlib.sha256(data).hexdigest()
    assert data.count(b"\n") == 2
    lines = data.decode("utf-8").splitlines()
    first = dict(zip(export.EXPORT_FIELDS, FIRST, strict=True))
    first["priority"] = "1500.0000"  # priority keeps its four places (money() would give two)
    assert lines[0] == canonical(first)
    assert lines[1] == canonical(dict(zip(export.EXPORT_FIELDS, SECOND, strict=True)))
    assert "ORDER BY e.id" in conn.statements[0]


def test_export_formats_money_priority_and_time_as_the_contract_says(tmp_path: Path) -> None:
    path = tmp_path / "e.jsonl"
    export.export(_Conn([FIRST]), path)  # type: ignore[arg-type]
    record = json.loads(path.read_text(encoding="utf-8"))
    assert set(record) == set(export.EXPORT_FIELDS)
    assert record["value_at_risk_eur"] == "200.00"
    assert record["priority"] == "1500.0000"
    assert record["evidence_at"] == "2018-03-06T00:00:00Z"
    assert record["subject_type"] == "po_item"


def test_export_keeps_missing_values_as_null_and_is_repeatable(tmp_path: Path) -> None:
    first = tmp_path / "a.jsonl"
    second = tmp_path / "b.jsonl"
    sha_a = export.export(_Conn([SECOND]), first)  # type: ignore[arg-type]
    sha_b = export.export(_Conn([SECOND]), second)  # type: ignore[arg-type]
    assert sha_a == sha_b
    record = json.loads(first.read_text(encoding="utf-8"))
    assert record["priority"] is None
    assert record["subject_type"] is None
    assert record["value_at_risk_eur"] is None


def test_export_of_no_rows_writes_an_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    sha = export.export(_Conn([]), path)  # type: ignore[arg-type]
    assert path.read_bytes() == b""
    assert sha == hashlib.sha256(b"").hexdigest()
