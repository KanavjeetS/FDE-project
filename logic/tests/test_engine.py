"""Zen decision tables, manifest and engine (PHASE_4_PLAN §3, §5.2, §7.1 task 4.4)."""

import hashlib
import json
import random
import re
import shutil
from pathlib import Path
from typing import Any, cast

import pytest
import zen

from ct_logic.engine import ZenEngine, load_manifest
from ct_logic.paths import RULES_DIR
from ct_logic.types import RULE_IDS, Decision, InputValue

CASES_DIR = RULES_DIR / "tests"
CELL = re.compile(r'^$|^(true|false)$|^(<=|>=|<|>) -?[0-9]+$|^"[A-Z0-9_]+"(, "[A-Z0-9_]+")*$')
OUTPUT_IDS = ("fire", "severity", "reason")


def _rule_file(rule_id: str) -> Path:
    return RULES_DIR / f"{rule_id.lower()}.json"


def _manifest() -> dict[str, dict[str, str]]:
    text = (RULES_DIR / "manifest.json").read_text(encoding="utf-8")
    return cast(dict[str, dict[str, str]], json.loads(text))


def _doc(rule_id: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(_rule_file(rule_id).read_text(encoding="utf-8")))


def _table(rule_id: str) -> dict[str, Any]:
    (node,) = [n for n in _doc(rule_id)["nodes"] if n["type"] == "decisionTableNode"]
    return cast(dict[str, Any], node["content"])


def _input_ids(rule_id: str) -> list[str]:
    return [column["id"] for column in _table(rule_id)["inputs"]]


def _cases(rule_id: str) -> list[dict[str, Any]]:
    path = CASES_DIR / f"{rule_id.lower()}.cases.json"
    return cast(list[dict[str, Any]], json.loads(path.read_text(encoding="utf-8")))


@pytest.fixture(scope="module")
def zen_engine() -> ZenEngine:
    return ZenEngine()


def test_every_rule_file_has_the_jdm_shape() -> None:
    for rule_id in RULE_IDS:
        doc = _doc(rule_id)
        assert doc["contentType"] == "application/vnd.gorules.decision"
        assert [node["type"] for node in doc["nodes"]] == [
            "inputNode",
            "decisionTableNode",
            "outputNode",
        ]
        assert {(e["sourceId"], e["targetId"]) for e in doc["edges"]} == {
            ("in", "table"),
            ("table", "out"),
        }
        table = _table(rule_id)
        assert table["hitPolicy"] == "first"
        for column in table["inputs"]:
            assert column["id"] == column["name"] == column["field"]
        assert [column["id"] for column in table["outputs"]] == list(OUTPUT_IDS)


def test_rows_have_unique_ids_and_exactly_the_table_columns() -> None:
    for rule_id in RULE_IDS:
        table = _table(rule_id)
        expected = {"_id", *_input_ids(rule_id), *OUTPUT_IDS}
        row_ids = [row["_id"] for row in table["rules"]]
        assert len(row_ids) == len(set(row_ids)), rule_id
        for row in table["rules"]:
            assert set(row) == expected, (rule_id, row["_id"])


def test_last_row_is_the_catch_all() -> None:
    for rule_id in RULE_IDS:
        last = _table(rule_id)["rules"][-1]
        assert all(last[column] == "" for column in _input_ids(rule_id)), rule_id
        assert last["fire"] in ("true", "false")


def test_every_input_cell_matches_the_grammar() -> None:
    for rule_id in RULE_IDS:
        for row in _table(rule_id)["rules"]:
            for column in _input_ids(rule_id):
                assert CELL.match(row[column]), (rule_id, row["_id"], column, row[column])


def test_manifest_covers_every_rule_and_matches_the_files() -> None:
    manifest = _manifest()
    assert set(manifest) == set(RULE_IDS)
    for rule_id in RULE_IDS:
        entry = manifest[rule_id]
        assert entry["file"] == _rule_file(rule_id).name
        assert entry["version"] == "1"
        assert entry["sha256"] == hashlib.sha256(_rule_file(rule_id).read_bytes()).hexdigest()


def test_a_byte_change_without_a_manifest_update_is_refused(tmp_path: Path) -> None:
    for path in RULES_DIR.glob("*.json"):
        shutil.copy(path, tmp_path / path.name)
    changed = tmp_path / "r8.json"
    changed.write_bytes(changed.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="R8"):
        ZenEngine(tmp_path)


def test_rule_version_is_rule_version_and_hash_prefix() -> None:
    versions = load_manifest()
    assert set(versions) == set(RULE_IDS)
    assert versions["R8"] == "R8-1+" + _manifest()["R8"]["sha256"][:8]


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_every_case_passes_through_zen(zen_engine: ZenEngine, rule_id: str) -> None:
    cases = _cases(rule_id)
    assert cases, rule_id
    for case in cases:
        decision = zen_engine.decide(rule_id, case["input"])  # type: ignore[arg-type]
        assert decision == Decision(**case["expected"]), case["name"]


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_every_row_is_hit_by_a_case(rule_id: str) -> None:
    decision = zen.ZenEngine().create_decision(_rule_file(rule_id).read_text(encoding="utf-8"))
    hit: set[str] = set()
    for case in _cases(rule_id):
        trace = decision.evaluate(case["input"], {"trace": True})["trace"]
        hit |= _matched_row_ids(trace)
    assert hit == {row["_id"] for row in _table(rule_id)["rules"]}


def _matched_row_ids(trace: dict[str, Any]) -> set[str]:
    """The `_id` of the row Zen matched, from each decision table node of the trace."""
    found: set[str] = set()
    for node in trace.values():
        trace_data = node.get("traceData") or {}
        rule = trace_data.get("rule") or {}
        if "_id" in rule:
            found.add(rule["_id"])
    return found


def test_the_same_inputs_return_the_cached_decision(zen_engine: ZenEngine) -> None:
    first = zen_engine.decide("R8", {"late_days": 7})
    assert zen_engine.decide("R8", {"late_days": 7}) is first
    assert first == Decision(fire=True, severity="MEDIUM", reason="PAID_LATE")


def test_engine_name_and_unknown_rule(zen_engine: ZenEngine) -> None:
    assert zen_engine.name == "zen"
    with pytest.raises(KeyError):
        zen_engine.decide("R9", {"late_days": 1})  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def unbanded_engine() -> ZenEngine:
    return ZenEngine(banding=False)


def _numeric_thresholds(rule_id: str) -> dict[str, list[int]]:
    found: dict[str, set[int]] = {}
    for row in _table(rule_id)["rules"]:
        for column in _input_ids(rule_id):
            match = re.fullmatch(r"(<=|>=|<|>) (-?[0-9]+)", row[column])
            if match is not None:
                found.setdefault(column, set()).add(int(match.group(2)))
    return {column: sorted(values) for column, values in found.items()}


def _literal_values(rule_id: str) -> dict[str, list[InputValue]]:
    """Boolean and string columns: every literal in their cells, plus one value no cell names."""
    values: dict[str, list[InputValue]] = {}
    numeric = _numeric_thresholds(rule_id)
    for column in _input_ids(rule_id):
        if column in numeric:
            continue
        literals: list[InputValue] = []
        for row in _table(rule_id)["rules"]:
            cell = row[column]
            if cell in ("true", "false"):
                literals.append(cell == "true")
            elif cell:
                literals.extend(part.strip('"') for part in cell.split(", "))
        if any(isinstance(item, bool) for item in literals):
            values[column] = [True, False]
        else:
            values[column] = [*literals, "ZZZ_NO_CELL"]
    return values


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_banded_engine_agrees_with_unbanded_zen(
    zen_engine: ZenEngine,
    unbanded_engine: ZenEngine,
    rule_id: str,
) -> None:
    """Banding must not change a decision: thresholds, threshold +/- 1, seeded random inputs."""
    thresholds = _numeric_thresholds(rule_id)
    literals = _literal_values(rule_id)
    bases = [dict(case["input"]) for case in _cases(rule_id)]
    inputs: list[dict[str, InputValue]] = []
    for base in bases:
        for column, values in thresholds.items():
            for value in values:
                for delta in (-1, 0, 1):
                    inputs.append({**base, column: value + delta})
    rng = random.Random(20261213)
    for _ in range(2000):
        candidate: dict[str, InputValue] = {}
        for column in _input_ids(rule_id):
            if column in thresholds:
                low = min(thresholds[column]) - 5
                high = max(thresholds[column]) + 5
                candidate[column] = rng.randint(low, high)
            elif column in literals:
                candidate[column] = rng.choice(literals[column])
            else:
                candidate[column] = rng.choice(bases)[column]
        inputs.append(candidate)
    for values in inputs:
        banded = zen_engine.decide(rule_id, values)  # type: ignore[arg-type]
        raw = unbanded_engine.decide(rule_id, values)  # type: ignore[arg-type]
        assert banded == raw, values
