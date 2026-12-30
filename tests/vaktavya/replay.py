"""Reproduce public discrepancies. Read pinned local objects only, without fetching."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REFS = {
    "main": "a56110c77807caffacc600a1a2f30357447621af",
    "draft": "dcb69a896d13daa39171d2e6bcd9e6923a63e17c",
}
OPS = "b7d17c18cb353cecc74d4f2807ed6271547d9adeba3b8463e06d46d244c15b4e"
BILLING = "06923c951400e6244f6cc0eb7323e6e0552d1624f169965bfc869f3f3c0b5716"
BOOKS = {
    "local/reports/operations_workbook.xlsx": OPS,
    "s3/reports/operations_workbook.xlsx": OPS,
    "sharepoint/finance/billing_snapshot.xlsx": BILLING,
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage(source, target):
    target.mkdir()
    for index, (rel, checksum) in enumerate(BOOKS.items()):
        path = source / rel
        if not path.resolve(strict=True).is_relative_to(source.resolve()) or not path.is_file():
            raise ValueError("fixture outside approved root")
        with path.open("rb") as handle:
            raw = handle.read(4_194_305)
        if len(raw) > 4_194_304 or digest(raw) != checksum:
            raise ValueError(f"fixture identity mismatch at position {index}")
        (target / f"{index}.xlsx").write_bytes(raw)


def git(*args, output=subprocess.PIPE):
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("git unavailable")
    return subprocess.run(  # noqa: S603 - fixed Git operations on pinned objects
        [executable, "--no-replace-objects", *args],
        cwd=ROOT,
        stdout=output,
        check=True,
        timeout=90,
        env={"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    ).stdout


def export(folder):
    with tempfile.TemporaryFile() as buf:
        for label, sha in REFS.items():
            buf.seek(0)
            buf.truncate()
            git("archive", "--format=tar", sha, output=buf)
            buf.seek(0)
            with tarfile.open(fileobj=buf) as archive:
                if any(not (e.isfile() or e.isdir()) for e in archive):
                    raise ValueError("unexpected archive member")
                archive.extractall(folder / label, filter="data")


def command(cwd, *args, stdin=None):
    return subprocess.run(  # noqa: S603 - trusted interpreter, fixed test commands
        [sys.executable, "-B", *args],
        cwd=cwd,
        input=stdin,
        capture_output=True,
        env={
            "HOME": str(cwd.parent),
            "TMPDIR": str(cwd.parent),
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": "logic/src:dataplane/src:knowledge/src",
        },
        timeout=120,
        check=False,
    )


def collect(folder, label):
    cwd = folder / label
    fetch = command(cwd, "-I", "infra/scripts/test_fetch_datasets.py")
    probe = command(cwd, "-", stdin=(HERE / "public_probe.py").read_bytes())
    load = command(
        cwd,
        "-I",
        "../draft/scripts/bench_load_gate.py",
        "--implementation",
        "tests/load/thresholds.py",
    )
    results = {
        "ref": REFS[label],
        "tree": git("rev-parse", REFS[label] + "^{tree}").decode().strip(),
        "exits": [fetch.returncode, probe.returncode, load.returncode],
        "fetch": [s for s in fetch.stdout.decode().splitlines() if s.startswith("PASS ")],
        "locks": {p: digest((cwd / p).read_bytes()) for p in ("uv.lock", "web/pnpm-lock.yaml")},
    }
    for name, proc in [("fetch", fetch), ("probe", probe), ("load", load)]:
        if proc.stderr:
            results[name + "_stderr_hash"] = digest(proc.stderr)
        if name != "fetch":
            try:
                results[name] = json.loads(proc.stdout)
            except ValueError:
                results[name + "_error"] = "missing or invalid output"
    return results


def verify(label, evidence):
    """Refuse missing evidence, unexpected successes and drift. Never award release credit."""

    def require(condition, check):
        if not condition:
            raise ValueError(f"{label} baseline drift: {check}")

    main_ref = label == "main"
    require(evidence["exits"] == [0, 0, int(main_ref)], "exit")
    require(evidence["ref"] == REFS[label], "identity")
    require(len(evidence["fetch"]) == len(set(evidence["fetch"])) == 14, "fetch")
    require(not any(k.endswith("_stderr_hash") for k in evidence), "stderr")
    load = evidence["load"]
    require(load["total"] == len(load["results"]) == 8, "verdict count")
    require(load["matched"] == (3 if main_ref else 8), "verdict matches")
    require(
        load["fixture_sha256"]
        == "be46ac73acb3ba219bc95aee06d2c70ef1a593ea2d7e58b7aa58e29d789bab41",
        "fixture",
    )
    expected = [0, 1, 1, 1, 2, 2, 2, 1]
    require([c["expected"] for c in load["results"]] == expected, "verdict oracle")
    observed = [0, 1, 0, 0, 0, 0, 0, 1] if main_ref else expected
    require([c["observed"] for c in load["results"]] == observed, "verdict codes")
    probe = evidence["probe"]
    vectors = probe["vectors"]
    require(len(vectors) == 65 and all(v[2] == v[3] for v in vectors), "rule vectors")
    require(
        [row[-2:] for row in probe["r1"]]
        == [
            [False, "WITHIN_TOLERANCE"],
            [True, "GAP"],
            [True, "MISSING_GOODS"],
            [False, "AWAITING_GR"],
            [False, "SKIPPED_FLOW"],
            [False, "SKIPPED_FLOW"],
            [False, "WITHIN_TOLERANCE"],
        ],
        "R1",
    )
    require(probe["r1"][-1][2:5] == ["100", "500", "500"], "over-order")
    require(probe["r2"] == [[False, False, "NO_CLEARING"], [True, True, "PAID_BEFORE_GR"]], "R2")
    require(probe["keys"] == ["inv.sim.A-B"] * 3, "key collision")
    require(
        probe["books"]
        == [[OPS, [4, 2, 24], 4], [OPS, [4, 2, 24], 4], [list(BOOKS.values())[2], [4, 96], 4]],
        "worksheets",
    )
    routes = probe["routes"]
    names = ["invoices_on_hold", "open_invoice_value"] if main_ref else ["invoice_summary"] * 2
    require([q["params"]["metric"] for q in routes] == [*names, "open_invoice_value"], "metrics")
    require(all(q["kind"] == "sql" for q in routes), "route")
    if main_ref:
        require("450.00 EUR" in probe["count_answer"], "count shown as money")
    else:
        require([q["measure"] for q in routes] == ["count", "average", "sum"], "measure")
        require(
            [q["params"]["params"] for q in routes[:2]]
            == [{"population": "held"}, {"population": "open"}],
            "population",
        )

    # Independent public diagnostic snapshots. These are not secret or release oracles.
    fingerprints = {
        "main": "11c0214ee1a42a65bb0b8b1ed713c101f1dc1b552553b7bba0aeb4d494b63b4e",
        "draft": "8c20a580574cbe2a09937d652a2df55909382066eff69a8d1b9953d6ec28e908",
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False)
    require(digest(canonical.encode()) == fingerprints[label], "complete evidence fingerprint")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path, help="04_synthetic_data/fixtures directory")
    parser.add_argument("output", type=Path, help="new directory outside the source tree")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12) or version("openpyxl") != "3.1.5":
        parser.error("requires Python 3.12 and openpyxl 3.1.5")
    if args.output.resolve().is_relative_to(ROOT):
        parser.error("write receipts outside this checkout")
    args.output.mkdir(exist_ok=False)
    first = {}
    for iteration in (1, 2):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            stage(args.fixtures, folder / "books")
            export(folder)
            for label in REFS:
                started = datetime.now(UTC).isoformat()
                before = time.monotonic()
                results = collect(folder, label)
                receipt = {
                    "protocol": "M1.public.v1",
                    "release_credit": False,
                    "iteration": iteration,
                    "started": started,
                    "elapsed_ms": round((time.monotonic() - before) * 1000),
                    "python": platform.python_version(),
                    "openpyxl": version("openpyxl"),
                    "fixtures": BOOKS,
                    "evidence": results,
                    "tools": {
                        p.name: digest(p.read_bytes())
                        for p in [HERE / "public_probe.py", Path(__file__)]
                    },
                }
                path = args.output / f"{label}-{iteration}.json"
                path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
                print(path.name, results["exits"], digest(path.read_bytes()))
                verify(label, results)
                if results != first.setdefault(label, results):
                    raise ValueError(f"non-repeatable observations for {label}")
        if folder.exists():
            raise RuntimeError("temporary export still present")


if __name__ == "__main__":
    main()
