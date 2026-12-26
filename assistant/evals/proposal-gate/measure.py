"""Offline measurement of the production proposal gate, not a benchmark of any language model."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from ct_assistant.model.base import ModelResponse, ToolUse, Usage
from ct_assistant.model.fake import FakeClient
from ct_assistant.run import RunDeps, RunRequest, run_case
from ct_assistant.store import MemoryRunStore
from ct_assistant.tools.base import ToolContext
from ct_assistant.wiring import ToolCtxRuntime, ValidatorChecker

HERE = Path(__file__).resolve().parent
RULES = HERE.parents[2] / "logic" / "rules"
PACKET_SHA = "abf7a1d55d373ad957d3ec7f8f8164cea5543662edb0a7759c306c0609af30c7"
SUBJECT = "inv.fixture.mint"
SUPPLIER = "sup.fixture.onyx"


class ReadFixture:
    """Real in-memory SQLite SELECTs over synthetic rows. No PostgreSQL roles or network."""

    def __init__(self, connection: sqlite3.Connection, held: bool) -> None:
        self.connection = connection
        connection.row_factory = sqlite3.Row
        connection.executescript("""
        ATTACH ':memory:' AS ont; ATTACH ':memory:' AS feat; ATTACH ':memory:' AS ops;
        CREATE TABLE ont.invoice (id, erp_name, supplier_invoice_no, amount_eur, outstanding_eur,
          status, is_return, on_hold, hold_comment, posted_at, due_date, po_item_id, supplier_id);
        CREATE TABLE ont.supplier (id, vendor_code, name, blocked_for_invoices, contact_email,
          risk_score, legal_entity_id, rating, payment_terms);
        CREATE TABLE ont.property (object_type, name, provenance_class);
        CREATE TABLE feat.supplier_risk (as_of, score, band, supplier_id);
        CREATE TABLE ops.clock (id, as_of);
        INSERT INTO ops.clock VALUES ('main','2025-01-15');
        """)
        connection.execute(
            "INSERT INTO ont.invoice (id,amount_eur,outstanding_eur,status,on_hold,supplier_id)"
            " VALUES (?, '100.00', '84.30', 'SUBMITTED', ?, ?)",
            (SUBJECT, "true" if held else "false", SUPPLIER),
        )
        connection.execute("INSERT INTO ont.supplier (id,name) VALUES (?, 'Onyx')", (SUPPLIER,))
        for table, pragma in (
            ("invoice", "PRAGMA ont.table_info(invoice)"),
            ("supplier", "PRAGMA ont.table_info(supplier)"),
        ):
            for row in connection.execute(pragma):
                connection.execute(
                    "INSERT INTO ont.property VALUES(?,?, 'observed')", (table, row["name"])
                )
        connection.execute("PRAGMA query_only=ON")

    def fetch(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(sql.replace("%s", "?"), tuple(params))]


def measure(case: dict[str, Any]) -> dict[str, Any]:
    tools = (ToolUse("synth-tool", case["tool"], {}),) if "tool" in case else ()
    fixed = ModelResponse(
        "scripted-proposal",
        "tool_use" if tools else "end_turn",
        [],
        json.dumps(case["proposal"]),
        tools,
        Usage(),
    )
    rules = (HERE / "missing-rule-fixture") if case.get("missing_rule") else RULES
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as conn:
        db = ReadFixture(conn, bool(case.get("held")))
        context = ToolContext(db=db, rules_dir=rules, subject_key=SUBJECT)
        store = MemoryRunStore()
        deps = RunDeps(
            client=FakeClient(model="scripted-proposal", script=[fixed, fixed]),
            tools=ToolCtxRuntime(lambda: context),
            checker=ValidatorChecker(db, rules, legacy=True),
            store=store,
            run_id_factory=lambda: "fixture",
        )
        result = run_case(
            RunRequest(
                case.get("rule", "R1"),
                "Review billing discrepancy",
                "Invoice",
                SUBJECT,
                "2025-01-15T00:00:00Z",
            ),
            deps,
        )
        receipt = store.rows["fixture"]
        return {
            "id": case["id"],
            "expected": case["expected"],
            "actual": result.status,
            "reason": result.reason,
            "violations": sorted({v.kind for v in result.violations}),
            "scripted_turns": result.model_calls,
            "stored": receipt.status == result.status,
            "tool_calls": [c["name"] for c in receipt.input["tool_calls"]],
        }


def evaluate() -> dict[str, Any]:
    packet_bytes = (HERE / "cases.json").read_bytes()
    if hashlib.sha256(packet_bytes).hexdigest() != PACKET_SHA:
        raise ValueError("Frozen developer packet changed")
    rows = [measure(case) for case in json.loads(packet_bytes)]
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate case id")
    counts = {
        key: sum(r["expected"] == gold and r["actual"] == actual for r in rows)
        for key, gold, actual in [
            ("true_proposals", "PROPOSED", "PROPOSED"),
            ("false_proposals", "BLOCKED", "PROPOSED"),
            ("true_blocks", "BLOCKED", "BLOCKED"),
            ("false_blocks", "PROPOSED", "BLOCKED"),
        ]
    }
    return {
        "packet_sha256": PACKET_SHA,
        "scope": "development, scripted proposed answers; "
        "real local run_case, tool registry, gate and synthetic SQLite reads; no live model",
        "counts": counts,
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
