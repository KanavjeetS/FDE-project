"""Summarize all four synthetic MCP timing logs; stop for missing or mismatched receipts."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

TRIALS = ("direct-1", "pooled-1", "pooled-2", "direct-2")
SERIES = ("lookup_cold", "sql_cold", "lookup_repeat", "sql_repeat")


def percentiles(values: list[int]) -> dict[str, float | int]:
    ordered = sorted(values)
    return {
        "n": len(values),
        **{
            label: round(ordered[math.ceil(len(ordered) * percentile) - 1] / 1e6, 6)
            for label, percentile in (("p50_ms", 0.50), ("p95_ms", 0.95))
        },
    }


def summarize(directory: Path) -> dict[str, Any]:
    rows: dict[str, Any] = {}
    all_modes: dict[str, dict[str, list[int]]] = {
        m: {s: [] for s in SERIES} for m in ("direct", "pooled")
    }
    pg = None
    for trial in TRIALS:
        raw = (directory / f"{trial}.log").read_bytes()
        data = [json.loads(s) for s in raw.splitlines() if s.startswith(b'{"diagnostic":')]
        if len(data) != 1:
            raise ValueError(f"{trial}: expected one complete diagnostic receipt")
        d = data[0]
        mode = trial.split("-")[0]
        if (d["diagnostic"], d["mode"], d["seed"], d["n_each"], d["unit"]) != (
            "served-financial-v1",
            mode,
            57121,
            48,
            "ns",
        ):
            raise ValueError(f"{trial}: incorrect run metadata")
        if pg is not None and d["pg"] != pg:
            raise ValueError(f"{trial}: conflicting database versions")
        pg = d["pg"]
        if set(d["samples"]) != set(SERIES):
            raise ValueError(f"{trial}: wrong routes or passes")
        for group, xs in d["samples"].items():
            if len(xs) != 48 or not all(type(x) is int and x > 0 for x in xs):
                raise ValueError(f"{trial}: missing or invalid {group} observations")
            all_modes[mode][group].extend(xs)
        rows[trial] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "samples": d["samples"],
            "summary": {s: percentiles(d["samples"][s]) for s in SERIES},
        }
    return {
        "protocol": "served-financial-v1",
        "postgres": pg,
        "seed": 57121,
        "units": {"samples": "ns", "percentiles": "ms"},
        "trials": rows,
        "pooled_by_mode": {
            m: {s: percentiles(xs) for s, xs in samples.items()} for m, samples in all_modes.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(summarize(Path(sys.argv[1])), sort_keys=True, separators=(",", ":")))
