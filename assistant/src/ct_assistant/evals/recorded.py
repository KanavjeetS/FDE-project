"""Recorded inputs for the offline eval (`make eval-offline`; PHASE_7_PLAN D15, task 7.10).

A recording holds, per case, what the run read (tool answers, the checker's verdicts, the facts
of record for the judge) and the answers of the model and the judge, keyed by request hash.
Replay needs no database and no network: the orchestrator runs unchanged against these doubles.

The shipped recording is FAKE: its answers are scripted and its facts invented. Its `source` field
says so, the runner labels every summary built from it, and its numbers are NOT model results.
A live recording (task 7.14) would replace it with a different source label.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from ct_assistant.model.base import ModelResponse
from ct_assistant.run import Violation
from ct_assistant.tools.base import ToolError
from ct_assistant.tools.registry import REGISTRY, tool_definitions

FORMAT: Final = "ct-assistant-eval-recordings-v1"


class RecordedTools:
    """A ToolRuntime that answers from a recording. A tool that was not recorded fails closed."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self._answers = dict(answers)

    def schemas(self) -> list[dict[str, Any]]:
        return tool_definitions()

    def names(self) -> frozenset[str]:
        return frozenset(REGISTRY)

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self._answers:
            raise ToolError("the tool has no recorded answer for this case")
        return self._answers[name]


class RecordedChecker:
    """A Checker that returns the recorded verdicts, one list per check call, in order."""

    def __init__(self, rounds: Sequence[Sequence[Mapping[str, str]]]) -> None:
        self._rounds = [list(verdicts) for verdicts in rounds]

    def check(self, output: Any, request: Any, supplier_key: str | None) -> list[Violation]:
        if not self._rounds:
            return []
        return [Violation(v["kind"], v["token"], v["where"]) for v in self._rounds.pop(0)]


class ConstantClient:
    """A judge-like client that gives one answer to any request. Only for recording fake answers."""

    provider: str = "fake"

    def __init__(self, model: str, response: ModelResponse) -> None:
        self.model = model
        self._response = response

    def create(self, request: Any) -> ModelResponse:
        return self._response


@dataclass(frozen=True)
class RecordedCase:
    kind: str
    case_id: str
    rule_id: str
    rule_reason: str
    subject_type: str
    subject_key: str
    exception_id: str | None
    case_ref: str | None
    as_of: str
    facts_of_record: str
    tool_answers: dict[str, Any] = field(default_factory=dict)
    checker_rounds: list[list[dict[str, str]]] = field(default_factory=list)


@dataclass(frozen=True)
class Recording:
    source: str
    model: str
    judge_model: str
    entries: dict[str, dict[str, Any]]
    cases: tuple[RecordedCase, ...]


def load_recording(path: Path) -> Recording:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("the recording file has an unsupported format")
    return Recording(
        source=str(data["source"]),
        model=str(data["model"]),
        judge_model=str(data["judge_model"]),
        entries=dict(data["entries"]),
        cases=tuple(RecordedCase(**row) for row in data["cases"]),
    )


def save_recording(path: Path, recording: Recording) -> None:
    payload = {
        "format": FORMAT,
        "source": recording.source,
        "model": recording.model,
        "judge_model": recording.judge_model,
        "entries": dict(sorted(recording.entries.items())),
        "cases": [asdict(case) for case in recording.cases],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, sort_keys=True, indent=1, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")
