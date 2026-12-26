"""On-disk completion receipts for one isolated benchmark runner per checkout."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ct_knowledge.bench.provenance import validate_run_id


def _put(directory: Path, name: str, payload: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as target:
        tmp = Path(target.name)
        try:
            target.write(payload)
            target.flush()
            os.fsync(target.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, directory / name)
    finally:
        tmp.unlink(missing_ok=True)


def begin_run(directory: Path, run_id: str) -> str:
    """Invalidate the last green run before starting work on an authorized local fixture."""
    directory.mkdir(parents=True, exist_ok=True)
    validate_run_id(run_id)
    _put(directory, "status.json", json.dumps({"run": run_id, "state": "incomplete"}).encode())
    (directory / "invocations").mkdir(exist_ok=True)
    try:
        (directory / "invocations" / run_id).touch(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("invocation ID already used; generate a fresh one") from exc
    return run_id


def complete_run(
    directory: Path, run_id: str, binding: dict[str, str], results: str, report: str
) -> None:
    status = json.loads((directory / "status.json").read_bytes())
    if status != {"run": run_id, "state": "incomplete"}:
        raise ValueError("benchmark invocation superseded or already complete")
    hashes = {}
    for name, data in (("results.json", results.encode()), ("report.md", report.encode())):
        _put(directory, name, data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    _put(
        directory,
        "status.json",
        json.dumps(
            {"run": run_id, "state": "complete", "sha256": hashes, "binding": binding}
        ).encode(),
    )


def read_complete(
    directory: Path, expected_run: str, expected_binding: dict[str, str]
) -> dict[str, Any]:
    status = json.loads((directory / "status.json").read_bytes())
    if status.get("state") != "complete":
        raise ValueError("benchmark did not complete; older results cannot satisfy this gate")
    if (
        status.get("run") != validate_run_id(expected_run)
        or status.get("binding") != expected_binding
    ):
        raise ValueError("wrong invocation, revision, configuration or workload")
    hashes = status.get("sha256", {})
    parsed = {}
    for name in ("results.json", "report.md"):
        data = (directory / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != hashes.get(name):
            raise ValueError("benchmark result and completion hashes do not match")
        if name == "results.json":
            parsed = json.loads(data)
    if not isinstance(parsed, dict):
        raise ValueError("benchmark receipt must describe one result object")
    return parsed
