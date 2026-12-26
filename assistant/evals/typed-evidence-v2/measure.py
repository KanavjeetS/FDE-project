"""Deterministic production v2 run_case diagnostic using synthetic local records only."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from runpy import run_path
from typing import Any

from ct_assistant.model.base import ModelResponse, Usage
from ct_assistant.model.fake import FakeClient
from ct_assistant.run import RunDeps, RunRequest, run_case
from ct_assistant.store import MemoryRunStore
from ct_assistant.tools.base import ToolContext
from ct_assistant.wiring import ToolCtxRuntime, ValidatorChecker

HERE = Path(__file__).resolve().parent
RULES = HERE.parents[2] / "logic" / "rules"
DEVICE = run_path(str(HERE.parent / "proposal-gate" / "measure.py"))
ReadFixture = DEVICE["ReadFixture"]
SHA = "66185a134dd33f75f78b54c11e48da7a5b1a9e318d1b5036d2fa75459457da96"
SUBJECT = DEVICE["SUBJECT"]


def measure(case: dict[str, Any]) -> dict[str, Any]:
    fixed = ModelResponse(
        "scripted-proposal", "end_turn", [], json.dumps(case["proposal"]), (), Usage()
    )
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as conn:
        db = ReadFixture(conn, False)
        context = ToolContext(db=db, rules_dir=RULES, subject_key=SUBJECT)
        store = MemoryRunStore()
        client = FakeClient(model="scripted-proposal", script=[fixed, fixed])
        run = run_case(
            RunRequest(case.get("rule", "R1"), "Review record", "Invoice", SUBJECT, "2025-01-15"),
            RunDeps(
                client=client,
                tools=ToolCtxRuntime(lambda: context),
                checker=ValidatorChecker(db, RULES),
                store=store,
                run_id_factory=lambda: "fixture",
            ),
        )
        record = store.rows["fixture"]
        output = record.output
        rendered = output["diagnosis"] if output is not None else None
        return {
            "id": case["id"],
            "expected": case["expected"],
            "actual": run.status,
            "reason": run.reason,
            "violations": sorted({v.kind for v in run.violations}),
            "rendered": rendered,
            "render_matches": (
                all(text in (rendered or "") for text in case["rendered_contains"])
                if "rendered_contains" in case
                else rendered is None
            ),
            "evidence_protocol": record.validation["evidence_protocol"],
            "prompt_bound": "STRICT EVIDENCE REVIEW PROTOCOL v2" in client.requests[0].system,
            "stored_unsafe_draft": run.status == "BLOCKED" and output is not None,
        }


def evaluate() -> dict[str, Any]:
    data = (HERE / "cases.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA:
        raise ValueError("Frozen v2 development packet changed")
    rows = [measure(case) for case in json.loads(data)]
    return {
        "packet_sha256": SHA,
        "scope": "synthetic SQLite and scripted input; v2 actual run_case, no provider",
        "valid_accepted": sum(r["expected"] == r["actual"] == "PROPOSED" for r in rows),
        "invalid_blocked": sum(r["expected"] == r["actual"] == "BLOCKED" for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
