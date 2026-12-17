"""GoRules Zen engine for the nine decision tables (PHASE_4_PLAN L13, §5.2).

Each table in ``logic/rules/<rule>.json`` is compiled once when the engine is built. Before the
cache lookup, integer inputs are banded: a value is replaced by a representative of the integers
that every comparison in its table treats the same way, so inputs the table cannot tell apart share
one Zen call. Decisions are cached on the banded inputs (bounded LRU).
"""

import functools
import hashlib
import json
import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol, cast

import zen

from ct_logic.paths import RULES_DIR
from ct_logic.reference import ReferenceEngine
from ct_logic.types import RULE_IDS, Decision, InputValue, RuleId

CACHE_SIZE: Final = 65_536
MANIFEST_NAME: Final = "manifest.json"
_SEVERITIES: Final = frozenset({"NONE", "LOW", "MEDIUM", "HIGH"})
NUMERIC_CELL: Final = re.compile(r"(<=|>=|<|>) (-?[0-9]+)")


class Engine(Protocol):
    name: str

    def decide(self, rule_id: RuleId, inputs: Mapping[str, InputValue]) -> Decision: ...


@dataclass(frozen=True)
class _ManifestEntry:
    file: str
    version: str
    sha256: str
    text: str


@dataclass(frozen=True)
class _Bands:
    constants: Mapping[str, tuple[int, ...]]  # integer columns, only compared with numeric cells
    empty: frozenset[str]  # columns that no row reads


def _read_manifest(rules_dir: Path) -> dict[RuleId, _ManifestEntry]:
    """The table texts, each checked against its SHA-256 in the manifest (L14)."""
    raw = cast(
        dict[str, dict[str, str]],
        json.loads((rules_dir / MANIFEST_NAME).read_text(encoding="utf-8")),
    )
    if set(raw) != set(RULE_IDS):
        raise ValueError(f"manifest rules {sorted(raw)} differ from {list(RULE_IDS)}")
    entries: dict[RuleId, _ManifestEntry] = {}
    for rule_id in RULE_IDS:
        item = raw[rule_id]
        data = (rules_dir / item["file"]).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != item["sha256"]:
            raise ValueError(
                f"{rule_id}: {item['file']} changed without a manifest update "
                f"(manifest {item['sha256'][:8]}, file {digest[:8]})"
            )
        entries[rule_id] = _ManifestEntry(
            file=item["file"],
            version=item["version"],
            sha256=digest,
            text=data.decode("utf-8"),
        )
    return entries


def load_manifest(rules_dir: Path = RULES_DIR) -> dict[RuleId, str]:
    """Rule id -> stored rule version, ``"<RULE>-<version>+<sha256[:8]>"``."""
    return {
        rule_id: f"{rule_id}-{entry.version}+{entry.sha256[:8]}"
        for rule_id, entry in _read_manifest(rules_dir).items()
    }


def _decision_table(text: str) -> dict[str, Any]:
    doc = cast(dict[str, Any], json.loads(text))
    (node,) = [n for n in doc["nodes"] if n["type"] == "decisionTableNode"]
    return cast(dict[str, Any], node["content"])


def _column_bands(table: Mapping[str, Any]) -> _Bands:
    """Which columns can be banded: numeric-only columns, and columns no row reads.

    A column whose cells use any syntax other than ``<op> <integer>`` is left raw, as are
    boolean and string columns.
    """
    rows = cast(list[dict[str, str]], table["rules"])
    constants: dict[str, tuple[int, ...]] = {}
    empty: set[str] = set()
    for column_spec in table["inputs"]:
        column = cast(str, column_spec["id"])
        filled = [row[column] for row in rows if row[column] != ""]
        if not filled:
            empty.add(column)
            continue
        found: set[int] = set()
        for cell in filled:
            match = NUMERIC_CELL.fullmatch(cell)
            if match is None:
                break
            found.add(int(match.group(2)))
        else:
            constants[column] = tuple(sorted(found))
    return _Bands(constants=constants, empty=frozenset(empty))


def _band_value(value: int, constants: tuple[int, ...]) -> int:
    """A representative of ``value``'s band between the table's constants.

    A constant maps to itself. Any other value maps to an integer strictly inside its open interval
    (below the lowest constant: lowest - 1; above the highest: highest + 1). Every comparison
    ``<op> constant`` then gives the same answer for the value and its representative.
    """
    index = bisect_left(constants, value)
    if index < len(constants) and constants[index] == value:
        return value
    if index == 0:
        return constants[0] - 1
    if index == len(constants):
        return constants[-1] + 1
    return constants[index - 1] + 1


def _empty_like(value: InputValue) -> InputValue:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0
    return ""


class ZenEngine:
    """One Zen engine; one compiled decision per rule; results cached on the banded inputs."""

    name: str = "zen"

    def __init__(self, rules_dir: Path = RULES_DIR, *, banding: bool = True) -> None:
        entries = _read_manifest(rules_dir)
        engine = zen.ZenEngine()
        self._decisions: dict[RuleId, zen.ZenDecision] = {}
        self._bands: dict[RuleId, _Bands] = {}
        for rule_id in RULE_IDS:
            text = entries[rule_id].text
            decision = engine.create_decision(text)
            decision.validate()
            self._decisions[rule_id] = decision
            self._bands[rule_id] = _column_bands(_decision_table(text))
        self._banding = banding
        self._zen_calls = 0
        self._cached = functools.lru_cache(maxsize=CACHE_SIZE)(self._evaluate)

    @property
    def zen_calls(self) -> int:
        """Evaluations that reached Zen (cache misses) since the engine was built."""
        return self._zen_calls

    def _band(self, rule_id: RuleId, inputs: Mapping[str, InputValue]) -> dict[str, InputValue]:
        bands = self._bands[rule_id]
        banded: dict[str, InputValue] = {}
        for name, value in inputs.items():
            if name in bands.empty:
                banded[name] = _empty_like(value)
            elif name in bands.constants and type(value) is int:
                banded[name] = _band_value(value, bands.constants[name])
            else:
                banded[name] = value
        return banded

    def decide(self, rule_id: RuleId, inputs: Mapping[str, InputValue]) -> Decision:
        values = self._band(rule_id, inputs) if self._banding else dict(inputs)
        key = tuple(sorted((name, type(value), value) for name, value in values.items()))
        return self._cached(rule_id, key)

    def _evaluate(
        self,
        rule_id: RuleId,
        key: tuple[tuple[str, type, InputValue], ...],
    ) -> Decision:
        self._zen_calls += 1
        context = {name: value for name, _kind, value in key}
        response = self._decisions[rule_id].evaluate(context, {"trace": False})
        result = response["result"]
        fire = result.get("fire")
        severity = result.get("severity")
        reason = result.get("reason")
        if not isinstance(fire, bool) or severity not in _SEVERITIES or not isinstance(reason, str):
            raise ValueError(f"{rule_id}: no decision for {context!r}: {result!r}")
        return Decision(
            fire=fire,
            severity=cast(Literal["NONE", "LOW", "MEDIUM", "HIGH"], severity),
            reason=reason,
        )


def make_engine(name: Literal["zen", "reference"] = "zen") -> Engine:
    if name == "zen":
        return ZenEngine()
    if name == "reference":
        return ReferenceEngine()
    raise ValueError(f"unknown engine {name!r}")
