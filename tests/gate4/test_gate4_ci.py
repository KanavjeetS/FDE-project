"""Gate 4, G4.4 and G4.9: the checks that need no database (PHASE_4_PLAN section 9.1; task 4.21).

G4.4: the Zen rule files match the manifest, and every case in rules/tests passes in ZenEngine.
G4.9: coverage is the root pytest configuration (fail_under 85); this module only asserts it.
"""

from __future__ import annotations

import json
import tomllib

import pytest

from ct_logic.engine import ZenEngine
from ct_logic.types import RuleId
from gate4.gate4_support import PYPROJECT, RULE_IDS, RULES_DIR, load_json, sha256_file


def test_g4_4_manifest_lists_every_rule_with_a_matching_sha() -> None:
    """G4.4 passes when: "manifest SHAs match" (rules/manifest.json against the rule files)."""
    manifest = load_json(RULES_DIR / "manifest.json")
    assert sorted(manifest) == sorted(RULE_IDS)
    for rule, entry in manifest.items():
        path = RULES_DIR / entry["file"]
        assert path.is_file(), f"{rule}: {entry['file']} is missing"
        assert sha256_file(path) == entry["sha256"], f"{rule}: {entry['file']} changed"


@pytest.mark.parametrize("rule", RULE_IDS)
def test_g4_4_every_rule_has_a_cases_file(rule: str) -> None:
    """G4.4 passes when: "every rules/tests/*.cases.json" exists for every rule (table of §4.4)."""
    cases = RULES_DIR / "tests" / f"{rule.lower()}.cases.json"
    assert cases.is_file(), f"{cases.name} is missing"
    assert json.loads(cases.read_text(encoding="utf-8")), f"{cases.name} has no cases"


@pytest.mark.parametrize("rule", RULE_IDS)
def test_g4_4_every_case_passes_in_zen(rule: RuleId) -> None:
    """G4.4 passes when: "All rules/tests/*.cases.json pass" (ZenEngine, each expected row)."""
    engine = ZenEngine()
    cases = load_json(RULES_DIR / "tests" / f"{rule.lower()}.cases.json")
    failed: list[str] = []
    for case in cases:
        decision = engine.decide(rule, case["input"])
        got = {"fire": decision.fire, "severity": decision.severity, "reason": decision.reason}
        if got != case["expected"]:
            failed.append(str(case["name"]))
    assert failed == [], f"{rule}: cases that differ from the expected row: {failed}"


def test_g4_9_coverage_gate_is_85_percent_on_the_logic_packages() -> None:
    """G4.9 passes when: "pytest --cov=ct_logic --cov=ct_conformance >= 85 %" (root fail_under).

    The run itself is `make test-py`; this only asserts that the root configuration keeps the gate.
    """
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["coverage"]
    assert config["report"]["fail_under"] == 85
    assert {"ct_logic", "ct_conformance"} <= set(config["run"]["source"])
