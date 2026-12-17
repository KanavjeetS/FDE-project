"""The Zen tables and the Python twin must give the same decision on every rule case (L13)."""

import json

import pytest

from ct_logic.engine import make_engine
from ct_logic.paths import RULES_DIR
from ct_logic.types import RULE_IDS, RuleId


def _cases(rule_id: RuleId) -> list[dict[str, object]]:
    path = RULES_DIR / "tests" / f"{rule_id.lower()}.cases.json"
    loaded = json.loads(path.read_text(encoding="utf-8"))
    cases = loaded["cases"] if isinstance(loaded, dict) else loaded
    return [dict(case) for case in cases]


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_reference_twin_matches_zen_on_every_case(rule_id: RuleId) -> None:
    zen_engine = make_engine("zen")
    twin = make_engine("reference")
    cases = _cases(rule_id)
    assert cases, f"no cases for {rule_id}"
    for case in cases:
        inputs = case.get("inputs", case.get("input"))
        assert isinstance(inputs, dict), case
        assert twin.decide(rule_id, inputs) == zen_engine.decide(rule_id, inputs), inputs


def test_unknown_engine_name_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown engine"):
        make_engine("python")  # type: ignore[arg-type]
