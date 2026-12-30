"""Run only preregistered public M1 controls. Never interpret results as release evidence."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCK = HERE.parent.parent / "uv.lock"
SCHEMA = HERE / "freeze/gold.schema.json"
INVENTORY = HERE / "public-tests.json"
GOLD = "a085ebfaf4e281f3ddf1e1bdd669f2b76389ad21f4d6ed85951e4fd890ede2a3"
EXPECTED = "512f7b1b507b327ff12c253edfbd65f55ce6392945378e775918abf6917ccdb0"
SUITES = {"baseline": HERE, "freeze": HERE / "freeze"}


def checked(path, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("missing public input")
    contents = path.read_bytes()
    if hashlib.sha256(contents).hexdigest() != digest:
        raise ValueError("public input changed")
    return contents


def dependencies():
    """Read the locked control group for CPython on Linux. Never install from this process."""
    with LOCK.open("rb") as stream:
        packages = tomllib.load(stream)["package"]
    group = next(p for p in packages if p["name"] == "ct-workspace")
    pending = list(group["dev-dependencies"]["vaktavya-controls"])
    if {d["name"] for d in pending} != {"jsonschema", "cryptography"}:
        raise ValueError("control group changed")
    resolved = {}
    while pending:
        name = pending.pop()["name"]
        if name in resolved:
            continue
        matches = [p for p in packages if p["name"] == name]
        if len(matches) != 1:
            raise ValueError("ambiguous pin")
        pkg = matches[0]
        resolved[name] = pkg["version"]
        for dep in pkg.get("dependencies", []):
            # These are the only current conditions for this narrow control group.
            if dep.get("marker") not in (
                None,
                "implementation_name != 'PyPy'",
                "platform_python_implementation != 'PyPy'",
            ):
                raise ValueError("review new dependency marker")
            pending.append(dep)
    return resolved


def leaves(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from leaves(item)
        else:
            yield item


class Outcomes(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def child(name, output):
    # A child receives only a scratch directory and the schema path. Suppress raw diagnostics.
    expected = json.loads(checked(INVENTORY, EXPECTED))[name]
    suite = unittest.TestLoader().discover(str(SUITES[name]))
    ids = sorted(t.id() for t in leaves(suite))
    result = Outcomes()
    exact = bool(ids) and ids == sorted(expected)
    if exact:
        suite.run(result)
    verdict = (
        exact
        and result.testsRun == len(expected)
        and result.wasSuccessful()
        and not result.skipped
        and not result.expectedFailures
        and not result.unexpectedSuccesses
        and sorted(result.passed) == sorted(expected)
    )
    payload = {
        "suite": name,
        "expected": len(expected),
        "discovered": len(ids),
        "run": result.testsRun,
        "passed": len(result.passed),
        "errors": len(result.errors),
        "failures": len(result.failures),
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "identity_match": exact,
        "ok": verdict,
        "not_passed": sorted(set(expected) - set(result.passed)),
    }
    with output.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream)
    return 0 if verdict else 1


def execute(name):
    with tempfile.TemporaryDirectory() as temp:
        report = Path(temp) / "result.json"
        proc = subprocess.run(  # noqa: S603 - current interpreter, fixed local child entry point
            [sys.executable, "-IB", str(Path(__file__).resolve()), "--suite", name],
            cwd=temp,
            env={"HOME": temp, "TMPDIR": temp, "VE_M1_SCHEMA": str(SCHEMA)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=90,
        )
        if not report.is_file():
            return {"suite": name, "ok": False, "status": "no_result"}
        row = json.loads(report.read_bytes())
        row["exit"] = proc.returncode
        row["ok"] = row["ok"] and proc.returncode == 0
        return row


def run(diagnostic):
    checked(SCHEMA, GOLD)
    checked(INVENTORY, EXPECTED)
    versions = {}
    for name, locked in sorted(dependencies().items()):
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = None
        versions[name] = {"locked": locked, "installed": installed}
    compatible = (
        sys.platform == "linux"
        and sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 12)
    )
    complete = all(v["installed"] for v in versions.values())
    aligned = all(v["installed"] == v["locked"] for v in versions.values())
    authorized = compatible and complete and (aligned or diagnostic)
    results = [execute(name) for name in SUITES] if authorized else []
    ok = authorized and all(r["ok"] for r in results)
    status = "failed"
    if ok:
        status = "diagnostic_only" if diagnostic else "public_controls_passed"
    print(
        json.dumps(
            {
                "status": status,
                "release_credit": False,
                "python": platform.python_version(),
                "supported_runtime": compatible,
                "lock_versions_match": aligned,
                "packages": versions,
                "schema_sha256": GOLD,
                "inventory_sha256": EXPECTED,
                "suites": results,
            },
            sort_keys=True,
        )
    )
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--host-diagnostic", action="store_true", help="requires all packages")
    mode.add_argument("--suite", choices=SUITES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.suite:
            return child(args.suite, Path.cwd() / "result.json")
        return run(args.host_diagnostic)
    except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.TimeoutExpired):
        print('{"status":"preflight_failed","release_credit":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
