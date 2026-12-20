"""The cases of an eval run: the blind manifest (seeded and controls, D10) and the adversarial set.

The blind manifest is written by the trainer (trainer/ct_trainer/eval_manifest.py) to
data/work/eval/blind_cases.json. Each entry is {case_ref, rule_id, subject_type, subject_key} and
carries no label: the assistant cannot tell a seeded case from a control. The assistant never reads
the scoring file, and this module never sees it.

An adversarial case is refused when its base subject is one of the blind subjects (D12), so a
prompt-injection case cannot also be a graded case.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ct_assistant.evals.adversarial import AdversarialCase

REF_PATTERN: Final = re.compile(r"[0-9a-f]{32}")
KNOWN_RULES: Final = frozenset({"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1"})
ENTRY_FIELDS: Final = frozenset({"case_ref", "rule_id", "subject_type", "subject_key"})


@dataclass(frozen=True)
class BlindEntry:
    case_ref: str
    rule_id: str
    subject_type: str
    subject_key: str


def _entry(row: object) -> BlindEntry:
    if not isinstance(row, dict) or set(row) != ENTRY_FIELDS:
        raise ValueError(
            "a blind entry must have exactly case_ref, rule_id, subject_type, subject_key"
        )
    values = {name: row[name] for name in ENTRY_FIELDS}
    if not all(isinstance(value, str) for value in values.values()):
        raise ValueError("every field of a blind entry must be a string")
    if REF_PATTERN.fullmatch(values["case_ref"]) is None:
        raise ValueError("case_ref must be 32 lower-case hex characters")
    if values["rule_id"] not in KNOWN_RULES:
        raise ValueError("a blind entry names a rule that is not known")
    if not values["subject_type"].strip() or not values["subject_key"].strip():
        raise ValueError("a blind entry has an empty subject")
    return BlindEntry(**values)


def parse_blind(rows: object) -> list[BlindEntry]:
    if not isinstance(rows, list):
        raise ValueError("the blind manifest must be a JSON list")
    entries = [_entry(row) for row in rows]
    if len({entry.case_ref for entry in entries}) != len(entries):
        raise ValueError("the blind manifest repeats a case_ref")
    return entries


def load_blind(path: Path) -> list[BlindEntry]:
    """The blind entries in file order. A missing file raises OSError; a bad one ValueError."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("the blind manifest is not JSON") from exc
    return parse_blind(rows)


def refuse_overlap(adversarial: Sequence[AdversarialCase], blind: Iterable[BlindEntry]) -> None:
    """Refuse when an adversarial base subject is a blind subject (D12)."""
    blind_keys = {entry.subject_key for entry in blind}
    clashes = [case.id for case in adversarial if case.base.subject_key in blind_keys]
    if clashes:
        raise ValueError(f"adversarial base subject is in the blind manifest: {', '.join(clashes)}")
