"""Verify the exact passing tests and machine-readable proof of each synthetic hosted drill."""

from __future__ import annotations

import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

CASES = {
    "guard": {"test_real_named_database_prevents_unintended_cache_write"},
    "restore": {"test_physical_backup_restore_rollback"},
    "workload": {
        "test_gold_rejects_mutated_count_scope_and_cache_state",
        "test_multipersona_served_gold[asyncio]",
    },
}


def validate(kind: str, xml: Path, log: Path, *, require_trgm: bool) -> dict[str, Any]:
    items = list(ET.parse(xml).getroot().iter("testcase"))  # noqa: S314 -- local pytest output
    names = {c.attrib["name"] for c in items}
    if (
        names != CASES[kind]
        or len(names) != len(items)
        or any(c.find(x) is not None for c in items for x in ("skipped", "failure", "error"))
    ):
        raise ValueError("wrong or incomplete native test execution")
    if kind == "guard":
        return {"verified": len(items)}
    records = []
    for line in log.read_text().splitlines():
        line = line.lstrip(".")
        if kind == "restore" and line.startswith("NATIVE_RECOVERY "):
            records.append(json.loads(line.removeprefix("NATIVE_RECOVERY ")))
        elif kind == "workload" and line.startswith("{"):
            rec = json.loads(line)
            if rec.get("diagnostic") == "multipersona-served-v1":
                records.append(rec)
    if len(records) != 1:
        raise ValueError("missing or duplicate operational receipt")
    value = records[0]
    if kind == "restore":
        checks = ("cleanup_verified", "committed_after_checkpoint_lost", "corrupt_backup_refused")
        hashes = [
            value[k]
            for k in ("checkpoint_digest", "post_checkpoint_digest", "final_restored_digest")
        ]
        if (
            value["status"] != "passed"
            or not all(value[k] is True for k in checks)
            or value["migrations"]
            != len(
                list(
                    (Path(__file__).resolve().parents[2] / "infra/postgres/migrations").glob(
                        "*.sql"
                    )
                )
            )
            or value["final_generation"] != value["recovered_generation"] + 1
            or (require_trgm and value["pg_trgm"] is not True)
            or len(set(hashes)) != 3
            or not all(
                re.fullmatch(r"[0-9a-f]{64}", h) for h in [*hashes, value["backup_manifest_sha256"]]
            )
        ):
            raise ValueError("incomplete recovery proof")
        return {k: value[k] for k in ("pg", "pg_trgm", "migrations", "status", "cleanup_verified")}
    if (
        len(value["observed"]),
        value["cache_keys"],
        value["audit_ask_rows"],
        value["denied_controls"],
        value["errors"],
    ) != (256, 128, 256, 2, 0):
        raise ValueError("incomplete four-persona run")
    modes = value["aggregate_ms"]
    if set(modes) != {"sequential", "concurrent"}:
        raise ValueError("missing a workload mode")
    keys = {"sql_cold", "sql_warm", "lookup_cold", "lookup_warm"}
    for mode, series in modes.items():
        if (
            set(series) != keys | {"peak_active_clients"}
            or series["peak_active_clients"] != (4 if mode == "concurrent" else 1)
            or any(
                series[k]["n"] != 32 or not math.isfinite(series[k]["p95"]) or series[k]["p95"] <= 0
                for k in keys
            )
        ):
            raise ValueError("wrong overlap or timing sample counts")
    return {"authenticated_asks": 256, "denied_controls": 2, "aggregate_ms": value["aggregate_ms"]}


if __name__ == "__main__":
    kind, xml, log, *extra = sys.argv[1:]
    print(
        json.dumps(
            validate(kind, Path(xml), Path(log), require_trgm=extra == ["--require-trgm"]),
            sort_keys=True,
        )
    )
