"""Gate 4, G4.3: deterministic results across two runs (PHASE_4_PLAN section 9.1; task 4.21).

Reads ops.logic_run and the four export files that `make gate4` writes, in this order: gate4-noer
(resolve_entities false), gate4-a, gate4-b (the second end run), gate4-ref (the reference engine).
Read only. The fixture path test of task 4.18 is run by tests/smoke/logic, not here.
"""

from __future__ import annotations

from typing import Any

import pytest

from gate4.gate4_support import (
    END_OF_TIME,
    GATE4_EXPORTS,
    LOGIC_WORK,
    MAKE_GATE4,
    RULE_IDS,
    Conn,
    dict_rows,
    require_end_run,
    require_file,
    require_table,
    sha256_file,
)

COUNTERS: tuple[str, ...] = ("opened", "updated", "resolved", "reopened")


@pytest.fixture
def runs(owner: Conn) -> Conn:
    require_table(owner, "ops.logic_run", "make db-migrate")
    require_end_run(owner)
    return owner


def _export(name: str) -> str:
    return sha256_file(require_file(LOGIC_WORK / name, MAKE_GATE4))


def _latest_run(conn: Conn, digest: str, engine: str) -> dict[str, Any] | None:
    """The most recent run whose export has this sha256 and engine (ops.logic_run)."""
    found = dict_rows(
        conn,
        "SELECT run_id, engine, status, as_of, counts, export_sha256 FROM ops.logic_run "
        "WHERE export_sha256 = %s AND engine = %s ORDER BY started_at DESC, run_id DESC LIMIT 1",
        (digest, engine),
    )
    return found[0] if found else None


def test_g4_3_every_export_came_from_an_ok_end_run(runs: Conn) -> None:
    """G4.3 passes when: each of the four exports is the export of a recorded ok run at `end`
    (ops.logic_run.export_sha256), made by the zen engine except gate4-ref (reference)."""
    for name in GATE4_EXPORTS:
        digest = _export(name)
        engine = "reference" if "ref" in name else "zen"
        run = _latest_run(runs, digest, engine)
        assert run is not None, f"{name}: no {engine} run recorded with this export sha256"
        assert run["status"] == "ok", f"{name}: run {run['run_id']} is {run['status']}"
        assert run["as_of"] == END_OF_TIME, f"{name}: run {run['run_id']} is not at end"


def test_g4_3_zen_and_reference_exports_are_byte_identical() -> None:
    """G4.3 passes when: sha256(gate4-a) == sha256(gate4-b) == sha256(gate4-ref) (Zen = twin)."""
    names = ("gate4-a.jsonl", "gate4-b.jsonl", "gate4-ref.jsonl")
    digests = {name: _export(name) for name in names}
    assert len(set(digests.values())) == 1, f"export hashes differ: {digests}"


def test_g4_3_second_end_run_opens_updates_resolves_and_reopens_nothing(runs: Conn) -> None:
    """G4.3 passes when: "Second end run: every rule opened = updated = resolved = reopened = 0"
    (counts of the zen run that wrote gate4-b.jsonl)."""
    run = _latest_run(runs, _export("gate4-b.jsonl"), "zen")
    assert run is not None, "no zen run recorded with the gate4-b export sha256"
    counts: dict[str, Any] = run["counts"]
    changed: dict[str, dict[str, int]] = {}
    for rule in RULE_IDS:
        rule_counts = counts.get(rule, {})
        missing = [name for name in COUNTERS if name not in rule_counts]
        assert missing == [], f"{rule}: counts {missing} are missing from run {run['run_id']}"
        moved = {name: int(rule_counts[name]) for name in COUNTERS}
        if any(moved.values()):
            changed[rule] = moved
    assert changed == {}, f"the second run changed exceptions: {changed}"
