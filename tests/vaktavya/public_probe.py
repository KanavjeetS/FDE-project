"""Run inside a fixed public export with only three approved XLSX inputs."""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from ct_dataplane.bridge.keys import make_key
from ct_knowledge.ingest.parse import parse_file
from ct_knowledge.router import route
from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r1 import SPEC
from ct_logic.types import RunContext


def observe():
    engine = ReferenceEngine()
    vectors = []
    for path in sorted(Path("logic/rules/tests").glob("*.cases.json")):
        rule = path.name.split(".")[0].upper()
        for case in json.loads(path.read_bytes()):
            actual = asdict(engine.decide(rule, case["input"]))
            vectors.append([rule, case["name"], case["expected"], actual])
    now = datetime(2026, 12, 29, tzinfo=UTC)
    context = RunContext("audit", now, now, 100, Decimal(0), 0, Decimal(0), 0, False, {})
    three = "THREE_WAY_INV_AFTER_GR"
    witnesses = []
    for source, flow, invoice, receipt in [
        ("sim", three, "101", "100"),
        ("sim", three, "101.01", "100"),
        ("sim", three, "100", None),
        ("bpi", three, "100", None),
        ("sim", "TWO_WAY", "500", None),
        ("sim", "CONSIGNMENT", "500", "100"),
        ("sim", three, "500", "500"),
    ]:
        row = {
            "item_id": "item",
            "po_id": "order",
            "supplier_id": "supplier",
            "src_system": source,
            "flow_type": flow,
            "net_value_eur": Decimal(100),
            "inv_sum": Decimal(invoice),
            "n_inv": 1,
            "n_gr": int(receipt is not None),
            "receipt_eur": Decimal(receipt or "100"),
            "last_inv_at": now,
            "last_gr_at": now if receipt else None,
            "invoice_ids": ["i"],
            "gr_ids": ["g"] if receipt else [],
            "target_invoice_id": "i",
        }
        verdict = engine.decide("R1", SPEC.to_candidate(row, context).inputs)
        witnesses.append([source, flow, "100", invoice, receipt, verdict.fire, verdict.reason])
    timing = []
    for visible in (False, True):
        verdict = engine.decide(
            "R2",
            {
                "clear_visible": visible,
                "flow_type": "THREE_WAY_INV_BEFORE_GR",
                "is_service": False,
                "clear_before_gr": True,
                "value_cents": 10000,
            },
        )
        timing.append([visible, verdict.fire, verdict.reason])
    books = []
    for index in range(3):
        path = Path("../books") / f"{index}.xlsx"
        raw = path.read_bytes()
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            counts = [
                sum(any(v is not None for v in row) for row in sheet.values) - 1
                for sheet in book.worksheets
            ]
        finally:
            book.close()
        parsed = parse_file(raw, ".xlsx")
        books.append([hashlib.sha256(raw).hexdigest(), counts, len(parsed.records)])
    questions = (
        "How many invoices are on hold?",
        "What is the average value of open invoices?",
        "What is the total value of open invoices?",
    )
    observations = {
        "vectors": vectors,
        "r1": witnesses,
        "r2": timing,
        "books": books,
        "routes": [asdict(route(q)) for q in questions],
        "keys": [make_key("inv", "sim", value) for value in ("A:B", "A B", "A-B")],
    }
    if Path.cwd().name == "main":
        from ct_knowledge.answer import MetricEvidence, build

        evidence = MetricEvidence(
            "invoices_on_hold",
            "kl.v_metric_invoices_on_hold",
            ({"invoice_count": 3, "total_amount_eur": "450.00"},),
            "total_amount_eur",
        )
        observations["count_answer"] = build("sql", questions[0], [evidence]).text
    return observations


if __name__ == "__main__":
    print(json.dumps(observe(), sort_keys=True, allow_nan=False))
