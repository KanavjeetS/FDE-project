"""Reproduce negative controls for the load-verdict CLI; no servers, credentials or load.

Run: python scripts/bench_load_gate.py [--implementation PATH] [--output FILE]
Each case invokes the actual executable against generated, entirely synthetic telemetry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = "Type,Name,Request Count,Failure Count,95%,Max Response Time\n"
READ = "GET,orders,10,0,12,15"
WRITE = "POST,hold,10,0,8,14"
SUMMARY = ",Aggregated,20,0,12,15"
HEALTH = '{"ts":1,"free_ram_mb":3500,"oom_killed":[],"erp_cpu_pct":20}'
# expected: PASS, threshold failure or invalid measurements. The baseline is allowed
# to disagree: that mismatch is the observation, never a reason to edit inputs.
CASES = (
    ("clean", READ, SUMMARY, HEALTH, 0),
    ("slow_read", "GET,orders,10,0,2001,2010", SUMMARY, HEALTH, 1),
    ("concealed_failures", "GET,orders,10,5,12,15", SUMMARY, HEALTH, 1),
    ("unaccounted_requests", READ, ",Aggregated,20000,0,12,15", HEALTH, 1),
    ("missing_latency", "GET,orders,10,0,,15", SUMMARY, HEALTH, 2),
    ("negative_latency", "GET,orders,10,0,-12,15", SUMMARY, HEALTH, 2),
    ("missing_oom_obs", READ, SUMMARY, '{"ts":1,"free_ram_mb":3500}', 2),
    ("observed_oom", READ, SUMMARY, '{"ts":1,"free_ram_mb":3500,"oom_killed":["erp"]}', 1),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation", type=Path, default=ROOT / "tests/load/thresholds.py")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    implementation = args.implementation.resolve(strict=True)
    results = []
    with tempfile.TemporaryDirectory() as temp:
        stats, host = Path(temp) / "run.csv", Path(temp) / "host.jsonl"
        for name, read, summary, sample, expected in CASES:
            stats.write_text(HEADER + "\n".join((read, WRITE, summary)) + "\n", encoding="utf8")
            host.write_text(sample + "\n", encoding="utf8")
            observed = subprocess.run(  # noqa: S603 - developer-selected local CLI, fixed argv
                [
                    sys.executable,
                    str(implementation),
                    "--stats",
                    str(stats),
                    "--samples",
                    str(host),
                ],
                capture_output=True,
                check=False,
                timeout=10,
            ).returncode
            results.append({"case": name, "expected": expected, "observed": observed})
    matched = sum(row["expected"] == row["observed"] for row in results)
    report = {
        "scope": "synthetic verdict controls; no service traffic, no latency measurement",
        "fixture_sha256": hashlib.sha256(json.dumps(CASES).encode()).hexdigest(),
        "implementation_sha256": hashlib.sha256(implementation.read_bytes()).hexdigest(),
        "matched": matched,
        "total": len(results),
        "results": results,
    }
    payload = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf8")
    else:
        print(payload, end="")
    return int(matched != len(results))


if __name__ == "__main__":
    raise SystemExit(main())
