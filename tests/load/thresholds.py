"""Pass/fail thresholds for the Phase 9 load test (G9.7 reduced scale, G9.8 30 sites).

PHASE_9_PLAN section 1 (G9.7, G9.8) and D8. Pure: the checks take parsed rows and host samples
and return a verdict. The only I/O is the command line in main(), which reads a Locust
`<prefix>_stats.csv` and the `samples.jsonl` written by locustfile.py, and writes an evidence JSON
holding counts and timings only (no hostnames, credentials or request payloads).

Read latency is the worst p95 of any read endpoint, and write latency the worst p95 of any write
endpoint. That is stricter than a pooled percentile, which cannot be computed from per-endpoint
percentiles. Error rate is failures over all requests.

Usage: python tests/load/thresholds.py --stats PREFIX_stats.csv --samples samples.jsonl \
       [--scale "5 sites"] [--cpu-p95-limit 85] [--out docs/evidence/gate9/G9.7.json]
Exit codes: 0 pass, 1 fail, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final, Literal

P95_READ_LIMIT_MS: Final[float] = 2000.0
P95_WRITE_LIMIT_MS: Final[float] = 5000.0
ERROR_RATE_LIMIT: Final[float] = 0.01
MIN_FREE_RAM_MB: Final[float] = 1024.0
CPU_P95_LIMIT_PCT: Final[float] = 85.0
RESET_LIMIT_S: Final[float] = 600.0

AGGREGATED_NAME: Final[str] = "Aggregated"
RESET_TYPE: Final[str] = "RESET"
READ_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "Type",
    "Name",
    "Request Count",
    "Failure Count",
    "95%",
    "Max Response Time",
)

Kind = Literal["read", "write", "reset"]


def request_kind(method: str) -> Kind:
    """Classify a Locust Type value. Unknown methods count as writes (the stricter gate)."""
    if method == RESET_TYPE:
        return "reset"
    if method.upper() in READ_METHODS:
        return "read"
    return "write"


def percentile_nearest_rank(values: Sequence[float], pct: float) -> float:
    if not values:
        raise ValueError("no values to take a percentile of")
    ordered = sorted(values)
    rank = math.ceil(pct * len(ordered) / 100)
    index = min(max(rank, 1), len(ordered)) - 1
    return ordered[index]


@dataclass(frozen=True)
class RequestRow:
    """One Locust stats row. kind is the HTTP method, RESET for a reset, or "" for the total."""

    kind: str
    name: str
    count: int
    failures: int
    p95_ms: float
    max_ms: float


@dataclass(frozen=True)
class HostSample:
    ts: float
    free_ram_mb: float
    oom_killed: tuple[str, ...] = ()
    erp_cpu_pct: float | None = None


@dataclass(frozen=True)
class Limits:
    p95_read_ms: float = P95_READ_LIMIT_MS
    p95_write_ms: float = P95_WRITE_LIMIT_MS
    error_rate: float = ERROR_RATE_LIMIT
    min_free_ram_mb: float = MIN_FREE_RAM_MB
    reset_max_s: float = RESET_LIMIT_S


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    value: float | None
    limit: float | None
    detail: str = ""


@dataclass(frozen=True)
class Verdict:
    passed: bool
    checks: tuple[Check, ...]

    def to_dict(self) -> dict[str, object]:
        return {"passed": self.passed, "checks": [asdict(c) for c in self.checks]}


def load_stats_csv(text: str) -> tuple[RequestRow | None, list[RequestRow]]:
    """Parse Locust's stats CSV into (aggregate row or None, per-endpoint rows with requests)."""
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    missing = [column for column in REQUIRED_COLUMNS if column not in fields]
    if missing:
        raise ValueError(f"stats csv is missing columns: {', '.join(missing)}")
    aggregated: RequestRow | None = None
    endpoints: list[RequestRow] = []
    for raw in reader:
        row = RequestRow(
            kind=raw["Type"] or "",
            name=raw["Name"] or "",
            count=int(float(raw["Request Count"] or 0)),
            failures=int(float(raw["Failure Count"] or 0)),
            p95_ms=float(raw["95%"] or 0),
            max_ms=float(raw["Max Response Time"] or 0),
        )
        if row.name == AGGREGATED_NAME:
            aggregated = row
        elif row.count > 0:
            endpoints.append(row)
    return aggregated, endpoints


def parse_samples_jsonl(text: str) -> list[HostSample]:
    """Parse one JSON object per line: ts, free_ram_mb, oom_killed (list), erp_cpu_pct (or null)."""
    samples: list[HostSample] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        for key in ("ts", "free_ram_mb"):
            if key not in obj:
                raise ValueError(f"sample is missing {key}")
        cpu = obj.get("erp_cpu_pct")
        samples.append(
            HostSample(
                ts=float(obj["ts"]),
                free_ram_mb=float(obj["free_ram_mb"]),
                oom_killed=tuple(str(name) for name in obj.get("oom_killed", [])),
                erp_cpu_pct=None if cpu is None else float(cpu),
            )
        )
    return samples


def _latency_check(name: str, worst_ms: float | None, limit_ms: float, absent: str) -> Check:
    if worst_ms is None:
        return Check(name, False, None, limit_ms, absent)
    return Check(name, worst_ms < limit_ms, worst_ms, limit_ms)


def evaluate(
    aggregated: RequestRow | None,
    endpoints: Sequence[RequestRow],
    samples: Sequence[HostSample],
    *,
    cpu_limit_pct: float | None = None,
    limits: Limits | None = None,
) -> Verdict:
    limits = limits or Limits()
    checks: list[Check] = []

    total = aggregated.count if aggregated is not None else 0
    checks.append(Check("requests_recorded", total > 0, float(total), 1.0))

    reads = [e for e in endpoints if request_kind(e.kind) == "read"]
    writes = [e for e in endpoints if request_kind(e.kind) == "write"]
    resets = [e for e in endpoints if request_kind(e.kind) == "reset"]

    checks.append(
        _latency_check(
            "p95_read_ms",
            max((e.p95_ms for e in reads), default=None),
            limits.p95_read_ms,
            "no read requests recorded",
        )
    )
    checks.append(
        _latency_check(
            "p95_write_ms",
            max((e.p95_ms for e in writes), default=None),
            limits.p95_write_ms,
            "no write requests recorded",
        )
    )

    if aggregated is not None and total > 0:
        rate = aggregated.failures / total
        checks.append(Check("error_rate", rate < limits.error_rate, rate, limits.error_rate))
    else:
        checks.append(Check("error_rate", False, None, limits.error_rate, "no requests recorded"))

    checks.append(Check("host_samples_present", len(samples) > 0, float(len(samples)), 1.0))

    if samples:
        min_free = min(s.free_ram_mb for s in samples)
        checks.append(
            Check(
                "free_ram_min_mb",
                min_free > limits.min_free_ram_mb,
                min_free,
                limits.min_free_ram_mb,
            )
        )
    else:
        checks.append(
            Check("free_ram_min_mb", False, None, limits.min_free_ram_mb, "no host samples")
        )

    oom_events = sum(len(s.oom_killed) for s in samples)
    checks.append(Check("no_oom_kills", oom_events == 0, float(oom_events), 0.0))

    if cpu_limit_pct is not None:
        cpu_values = [s.erp_cpu_pct for s in samples if s.erp_cpu_pct is not None]
        if cpu_values:
            cpu_p95 = percentile_nearest_rank(cpu_values, 95)
            checks.append(Check("erp_cpu_p95_pct", cpu_p95 < cpu_limit_pct, cpu_p95, cpu_limit_pct))
        else:
            checks.append(
                Check("erp_cpu_p95_pct", False, None, cpu_limit_pct, "no ERPNext CPU samples")
            )

    if resets:
        worst_reset_s = max(e.max_ms for e in resets) / 1000
        checks.append(
            Check(
                "reset_max_s", worst_reset_s < limits.reset_max_s, worst_reset_s, limits.reset_max_s
            )
        )

    return Verdict(passed=all(c.passed for c in checks), checks=tuple(checks))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate load-test thresholds (G9.7/G9.8).")
    parser.add_argument("--stats", type=Path, required=True, help="Locust PREFIX_stats.csv")
    parser.add_argument("--samples", type=Path, required=True, help="samples.jsonl from locustfile")
    parser.add_argument("--out", type=Path, default=None, help="evidence JSON to write")
    parser.add_argument("--scale", default="", help="label for the run, e.g. '5 sites'")
    parser.add_argument(
        "--cpu-p95-limit",
        type=float,
        default=None,
        help="also require ERPNext CPU p95 below this percent (G9.8 uses 85)",
    )
    args = parser.parse_args(argv)

    try:
        aggregated, endpoints = load_stats_csv(args.stats.read_text(encoding="utf-8"))
        samples = parse_samples_jsonl(args.samples.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"thresholds: cannot read input: {exc}", file=sys.stderr)
        return 2

    verdict = evaluate(aggregated, endpoints, samples, cpu_limit_pct=args.cpu_p95_limit)
    evidence = {"scale": args.scale, **verdict.to_dict()}
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")

    for check in verdict.checks:
        status = "PASS" if check.passed else "FAIL"
        line = f"{status} {check.name}: value={check.value} limit={check.limit} {check.detail}"
        print(line.rstrip())
    print("PASS overall" if verdict.passed else "FAIL overall")
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
