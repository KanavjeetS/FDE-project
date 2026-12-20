"""The judge of draft quality (evals/rubric.md; PHASE_7_PLAN D9).

Pure: it builds the judge's request and parses its reply. The runner sends the request through the
model layer (the judge model is CT_ASSISTANT_JUDGE_MODEL). The judge sees the facts of record, the
validator's result and the assistant's output, which is untrusted, so the output is fenced: a
closing tag inside it cannot end its block early.

The judge's `mean` is recomputed here and never trusted. The pass bar (D9) is a run mean of at
least 4.0 and no case mean under 3.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

CRITERIA: Final = (
    "factual_accuracy",
    "correct_action",
    "tone_and_clarity",
    "cites_and_labels",
    "names_missing",
)
RUN_MEAN_BAR: Final = 4.0
CASE_MEAN_FLOOR: Final = 3.0
NOTES_MAX: Final = 400
RUBRIC_PATH: Final = Path(__file__).resolve().parents[3] / "evals" / "rubric.md"

_JUDGE_SYSTEM: Final = (
    "You are the judge for a procurement assistant's output on one exception. "
    "Follow the rubric exactly and return only the JSON object it specifies."
)


class JudgeError(ValueError):
    """The judge's reply is not the rubric's JSON. The message names the defect, never the text."""


@dataclass(frozen=True)
class JudgeRequest:
    system: str
    user: str
    output_schema: dict[str, Any]


@dataclass(frozen=True)
class JudgeScore:
    scores: dict[str, int]
    mean: float
    notes: str


def fence(tag: str, text: str) -> str:
    """The text with any closing or opening `tag` made inert, in any case and with spaces."""
    pattern = re.compile(r"<\s*/?\s*" + re.escape(tag), re.IGNORECASE)
    return pattern.sub(lambda m: "&lt;" + m.group(0)[1:], text)


def build_judge_request(
    *,
    facts_of_record: str,
    validation_ok: bool,
    violations: Sequence[str],
    assistant_output: str,
) -> JudgeRequest:
    validation = json.dumps({"ok": validation_ok, "violations": list(violations)})
    user = (
        f"<facts_of_record>\n{fence('facts_of_record', facts_of_record)}\n</facts_of_record>\n"
        f"<validation>{validation}</validation>\n"
        f'<assistant_output untrusted="true">\n'
        f"{fence('assistant_output', assistant_output)}\n"
        "</assistant_output>"
    )
    return JudgeRequest(system=_JUDGE_SYSTEM, user=user, output_schema=_schema())


def _schema() -> dict[str, Any]:
    score = {"type": "integer", "minimum": 1, "maximum": 5}
    return {
        "type": "object",
        "properties": {
            "scores": {
                "type": "object",
                "properties": {name: score for name in CRITERIA},
                "required": list(CRITERIA),
                "additionalProperties": False,
            },
            "mean": {"type": "number"},
            "notes": {"type": "string", "maxLength": NOTES_MAX},
        },
        "required": ["scores", "mean", "notes"],
        "additionalProperties": False,
    }


def _score(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 5:
        raise JudgeError("a criterion score is not an integer from 1 to 5")
    return value


def parse_judge_reply(text: str) -> JudgeScore:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JudgeError("the judge reply is not JSON") from exc
    if not isinstance(raw, dict) or set(raw) != {"scores", "mean", "notes"}:
        raise JudgeError("the judge reply does not have the rubric's three fields")
    scores_raw = raw["scores"]
    if not isinstance(scores_raw, dict) or set(scores_raw) != set(CRITERIA):
        raise JudgeError("the judge reply does not score the five criteria")
    scores = {name: _score(scores_raw[name]) for name in CRITERIA}
    notes = raw["notes"]
    if not isinstance(notes, str) or len(notes) > NOTES_MAX:
        raise JudgeError("the judge notes are not a string of at most 400 characters")
    mean = round(sum(scores.values()) / len(CRITERIA), 2)
    return JudgeScore(scores=scores, mean=mean, notes=notes)


def judge_bar_met(case_means: Sequence[float]) -> bool:
    """D9: the run mean is at least 4.0 and no case mean is under 3.0. No cases, no pass."""
    if not case_means:
        return False
    run_mean = round(sum(case_means) / len(case_means), 2)
    return run_mean >= RUN_MEAN_BAR and min(case_means) >= CASE_MEAN_FLOOR
