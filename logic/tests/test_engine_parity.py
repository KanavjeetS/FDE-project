"""The Zen tables and the Python twin agree (PHASE_4_PLAN section 7.1, task 4.18).

Every case of logic/rules/tests/<rule>.cases.json and 500 random inputs per rule, drawn from
random.Random(20261213) over each input's domain, go through ZenEngine and ReferenceEngine.
The domain of an input comes from its table: numeric cells give integers around their constants
(with the constants and their neighbours drawn often), boolean cells give True/False, and quoted
enumerations give their listed values plus one value no row names.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from ct_logic.engine import ZenEngine
from ct_logic.paths import RULES_DIR
from ct_logic.reference import ReferenceEngine
from ct_logic.types import RULE_IDS, InputValue, RuleId

SEED = 20261213
SAMPLES = 500
NUMERIC = re.compile(r"(<=|>=|<|>) (-?[0-9]+)")
ENUM_TOKEN = re.compile(r'"([A-Z0-9_]+)"')
UNLISTED = "UNLISTED_VALUE"


def _table(rule_id: RuleId) -> dict[str, Any]:
    doc = json.loads((RULES_DIR / f"{rule_id.lower()}.json").read_text(encoding="utf-8"))
    (node,) = [n for n in doc["nodes"] if n["type"] == "decisionTableNode"]
    return dict(node["content"])


def _cases(rule_id: RuleId) -> list[dict[str, InputValue]]:
    path = RULES_DIR / "tests" / f"{rule_id.lower()}.cases.json"
    loaded = json.loads(path.read_text(encoding="utf-8"))
    cases = loaded["cases"] if isinstance(loaded, dict) else loaded
    inputs = [case.get("inputs", case.get("input")) for case in cases]
    assert all(isinstance(item, dict) for item in inputs), rule_id
    return [dict(item) for item in inputs]


def _drawer(table: Mapping[str, Any], column: str) -> Callable[[random.Random], InputValue] | None:
    """A function that draws one value of the column's domain, or None when no row constrains it."""
    cells = [row[column] for row in table["rules"] if row[column] != ""]
    if not cells:
        return None
    if all(NUMERIC.fullmatch(cell) for cell in cells):
        constants = sorted({int(NUMERIC.fullmatch(cell).group(2)) for cell in cells})  # type: ignore[union-attr]

        def numeric(rng: random.Random) -> InputValue:
            if rng.random() < 0.4:
                return rng.choice(constants) + rng.choice((-1, 0, 1))
            return rng.randint(constants[0] - 1000, constants[-1] + 1000)

        return numeric
    if any(cell in ("true", "false") for cell in cells):
        return lambda rng: rng.random() < 0.5
    tokens = sorted({token for cell in cells for token in ENUM_TOKEN.findall(cell)})
    assert tokens, f"column {column} has no domain"
    choices = [*tokens, UNLISTED]
    return lambda rng: rng.choice(choices)


def _random_inputs(
    rule_id: RuleId, base: Mapping[str, InputValue], rng: random.Random
) -> list[dict[str, InputValue]]:
    table = _table(rule_id)
    drawers = {column["id"]: _drawer(table, column["id"]) for column in table["inputs"]}
    samples: list[dict[str, InputValue]] = []
    for _ in range(SAMPLES):
        inputs = dict(base)
        for column, draw in drawers.items():
            if draw is not None:
                inputs[column] = draw(rng)
        samples.append(inputs)
    return samples


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_zen_and_twin_agree_on_every_case_and_on_random_inputs(rule_id: RuleId) -> None:
    zen = ZenEngine()
    twin = ReferenceEngine()
    cases = _cases(rule_id)
    rng = random.Random(SEED)
    inputs_list = [*cases, *_random_inputs(rule_id, cases[0], rng)]
    assert len(inputs_list) == len(cases) + SAMPLES
    for inputs in inputs_list:
        assert twin.decide(rule_id, inputs) == zen.decide(rule_id, inputs), (rule_id, inputs)


def test_random_inputs_are_typed_like_the_table() -> None:
    """Booleans stay booleans and integers stay integers (banding only reads plain ints)."""
    rng = random.Random(SEED)
    for rule_id in RULE_IDS:
        cases = _cases(rule_id)
        for inputs in _random_inputs(rule_id, cases[0], rng)[:20]:
            for name, value in inputs.items():
                base = cases[0][name]
                assert type(value) is type(base) or type(base) is str, (rule_id, name)
