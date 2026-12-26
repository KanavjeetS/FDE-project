"""One assistant run on one exception or review subject (PHASE_7_PLAN D4, D6; task 7.8).

Flow:
1. Prefetch (code, not the model): the rule, the exception (if any), the subject and its supplier of
   record, through the read-only tool runtime. Results are wrapped as untrusted blocks.
2. One model turn with those facts. The model may call read-only tools, at most MAX_TOOL_ROUNDS
   rounds; on the last round no tools are offered.
3. The final answer must match the output schema (schema.py) and pass the checker (validator and
   static pre-check, supplied by the caller). A failure gets one repair turn that lists the
   violations. A second failure, a refusal, a truncation, a tool name outside the registry, a model
   error or the budget gives status BLOCKED: nobody sees the draft.
4. Every run is written to the run store, PROPOSED or BLOCKED.

This module is on the run path. It must not import ct_assistant.review, ct_actions, httpx or
requests (PHASE_7_PLAN G7.8; checked by a test). Only review.py calls the action service.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from pydantic import ValidationError

from ct_assistant.actions_allowed import allowed_actions
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.model.base import (
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResponse,
    Usage,
)
from ct_assistant.model.pricing import BudgetExceeded, cost_usd
from ct_assistant.schema import AssistantOutput, output_json_schema
from ct_assistant.store import RunRecord, RunStore
from ct_assistant.untrusted import clean, wrap

MAX_TOOL_ROUNDS: Final = 4
FINAL_MAX_TOKENS: Final = 4096
EFFORT: Final = "medium"
PROMPT_DIR: Final = Path(__file__).resolve().parent / "prompts"
PROMPT_FILES: Final = ("system.md", "final.md", "repair.md")
PREFETCH_WORKERS: Final = 4
_ATTR_KEY: Final = re.compile(r"[A-Za-z0-9._:-]{1,120}")
_PLACEHOLDER: Final = re.compile(r"\{\{(\w+)\}\}")
#: The subject getter of each ontology key prefix, and its argument name (tools/registry.py).
_SUBJECT_CALLS: Final = (
    ("inv.", "get_invoice", "invoice_key"),
    ("po.", "get_po", "po_key"),
    ("poi.", "get_po_item", "po_item_key"),
)

Status = Literal["PROPOSED", "BLOCKED"]


class ToolError(Exception):
    """A tool failed. The message is a fixed code, never database text."""


class ToolRuntime(Protocol):
    """The read-only tools (D5). `call` raises on failure and is called from worker threads, so it
    must be safe to call concurrently (one connection per call)."""

    def schemas(self) -> list[dict[str, Any]]: ...

    def names(self) -> frozenset[str]: ...

    def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


@dataclass(frozen=True)
class Violation:
    kind: str
    token: str
    where: str

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "token": self.token, "where": self.where}


class Checker(Protocol):
    """The validator (D4 step 4; it includes the static pre-check, D8). Returns every violation.
    `supplier_key` is the supplier of record found by the prefetch, or None when none was found."""

    def check(
        self, output: AssistantOutput, request: RunRequest, supplier_key: str | None
    ) -> Sequence[Violation]: ...


@dataclass(frozen=True)
class RunRequest:
    rule_id: str
    rule_reason: str
    subject_type: str
    subject_key: str
    as_of: str
    exception_id: str | None = None
    case_ref: str | None = None


@dataclass
class RunDeps:
    client: ModelClient
    tools: ToolRuntime
    checker: Checker
    store: RunStore
    budget: EvalBudget | None = None
    run_id_factory: Callable[[], str] = field(default=lambda: new_run_id())
    clock: Callable[[], float] = field(default=time.perf_counter)


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: Status
    reason: str
    output: AssistantOutput | None
    violations: tuple[Violation, ...]
    outside_registry: bool
    stop: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    latency_ms: int
    model_calls: int
    tool_rounds: int


class _Stop(Exception):
    """Ends the run with a BLOCKED reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _State:
    deps: RunDeps
    request: RunRequest
    supplier_key: str | None = None
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    model_calls: int = 0
    tool_rounds: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost: Decimal = Decimal("0")
    outside: bool = False
    repaired: bool = False
    output: AssistantOutput | None = None
    violations: tuple[Violation, ...] = ()


def new_run_id() -> str:
    return "ar-" + uuid.uuid4().hex[:24]


def _template(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")


def _fill(template: str, values: Mapping[str, str]) -> str:
    """Replace every {{name}}. An unknown or unfilled placeholder is an error, never left in."""

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise KeyError(f"prompt placeholder {name} has no value")
        return values[name]

    text = _PLACEHOLDER.sub(sub, template)
    if "{{" in text:
        raise ValueError("a prompt placeholder was not filled")
    return text


def prompt_sha256(model: str, *, evidence_instruction: str = "") -> str:
    """The hash of the prompt templates and the model id: same prompts and model, same hash."""
    digest = hashlib.sha256()
    for name in PROMPT_FILES:
        digest.update(_template(name).encode("utf-8"))
        digest.update(b"\x00")
    if evidence_instruction:
        digest.update(evidence_instruction.encode("utf-8"))
        digest.update(b"\x00")
    digest.update(model.encode("utf-8"))
    return digest.hexdigest()


def _texts(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        return "\n".join(_texts(value) for value in node.values())
    if isinstance(node, list):
        return "\n".join(_texts(item) for item in node)
    return ""


def _attr_key(arguments: Mapping[str, Any]) -> str:
    """The key of a call as its untrusted block names it: its one argument, if an identifier."""
    value = next(iter(arguments.values()), "")
    text = value if isinstance(value, str) else ""
    return text if _ATTR_KEY.fullmatch(text) else "object"


def _subject_call(subject_key: str) -> tuple[str, dict[str, Any]]:
    for prefix, tool, argument in _SUBJECT_CALLS:
        if subject_key.startswith(prefix):
            return tool, {argument: subject_key}
    raise ValueError("the subject key has no known prefix")


def _supplier_of_record(results: Sequence[Any]) -> str | None:
    """The supplier key in the `supplier_id` field of the first result that carries one."""
    for result in results:
        obj = result.get("object") if isinstance(result, dict) else None
        fields = obj.get("fields") if isinstance(obj, dict) else None
        entry = fields.get("supplier_id") if isinstance(fields, dict) else None
        value = entry.get("value") if isinstance(entry, dict) else entry
        if isinstance(value, str) and value.startswith("sup."):
            return value
    return None


def _cost(client: ModelClient, usage: Usage) -> Decimal:
    if client.provider == "fake":
        return Decimal("0")  # scripted answers have no price; live and replayed calls do
    return cost_usd(client.model, usage)


def _invoke(tools: ToolRuntime, name: str, arguments: dict[str, Any]) -> tuple[Any, bool]:
    """One tool call with no shared state, so it can run in a worker thread. A failure is a fixed
    code, never the exception text."""
    try:
        return tools.call(name, dict(arguments)), False
    except Exception:  # any tool failure ends in the same fixed code
        return {"error": "TOOL_FAILED"}, True


def _untrusted_result(name: str, arguments: Mapping[str, Any], result: Any) -> str:
    body = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
    return wrap(name, _attr_key(arguments), body)


def _record_call(state: _State, name: str, arguments: dict[str, Any], result: Any) -> None:
    state.tool_log.append({"name": name, "arguments": dict(arguments)})
    state.tool_results.append({"name": name, "result": result})


def _prefetch(
    state: _State, pool: ThreadPoolExecutor
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The standard facts (D4 step 1), as a synthetic tool_use and tool_result pair per call."""
    req = state.request
    tools = state.deps.tools
    uses: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    fetched: dict[str, Any] = {}

    def stage(calls: list[tuple[str, dict[str, Any]]]) -> None:
        outcomes = list(pool.map(lambda call: _invoke(tools, call[0], call[1]), calls))
        for (name, arguments), (result, failed) in zip(calls, outcomes, strict=True):
            tool_id = f"prefetch_{len(uses) + 1}"
            _record_call(state, name, arguments, result)
            uses.append({"type": "tool_use", "id": tool_id, "name": name, "input": arguments})
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": _untrusted_result(name, arguments, result),
                    "is_error": failed,
                }
            )
            if failed:
                # These prefetches provide the minimum context, unlike optional follow-up reads.
                raise _Stop("REQUIRED_CONTEXT_UNAVAILABLE")
            if name == "get_rule" and isinstance(result, dict):
                manifest_check = (
                    result.get("object", {}).get("fields", {}).get("sha256_matches", {})
                )
                if manifest_check.get("value") == "false":
                    raise _Stop("RULE_INTEGRITY_MISMATCH")
            fetched[name] = result

    first: list[tuple[str, dict[str, Any]]] = [("get_rule", {"rule_id": req.rule_id})]
    if req.exception_id is not None:
        first.append(("get_exception", {"exception_id": req.exception_id}))
    stage(first)
    subject_tool, subject_args = _subject_call(req.subject_key)
    stage([(subject_tool, subject_args)])
    supplier = _supplier_of_record([fetched.get(subject_tool), fetched.get("get_exception")])
    state.supplier_key = supplier
    if supplier is not None:
        stage([("get_supplier", {"supplier_key": supplier})])
    return uses, results


def _system(req: RunRequest) -> str:
    return _fill(
        _template("system.md"),
        {
            "rule_id": req.rule_id,
            "allowed_actions": ", ".join(sorted(a.value for a in allowed_actions(req.rule_id))),
            "as_of": req.as_of,
        },
    )


def _final_prompt(req: RunRequest) -> str:
    return _fill(
        _template("final.md"),
        {
            "rule_id": req.rule_id,
            "rule_reason": req.rule_reason,
            "subject_type": req.subject_type,
            "subject_key": req.subject_key,
            "exception_id": req.exception_id or "none",
            "as_of": req.as_of,
            "max_tool_rounds": str(MAX_TOOL_ROUNDS),
        },
    )


def _repair_prompt(req: RunRequest, violations: Sequence[Violation]) -> str:
    listing = "\n".join(
        f"- {clean(v.kind)[:40]}, {clean(v.token)[:40]}, {clean(v.where)[:40]}" for v in violations
    )
    return _fill(
        _template("repair.md"),
        {
            "violations": listing or "- none",
            "allowed_actions": ", ".join(sorted(a.value for a in allowed_actions(req.rule_id))),
        },
    )


def _assistant_turn(resp: ModelResponse) -> dict[str, Any]:
    content = resp.content or [{"type": "text", "text": resp.text or "(empty)"}]
    return {"role": "assistant", "content": content}


def _call(
    state: _State, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> ModelResponse:
    deps = state.deps
    client = deps.client
    prompt_chars = len(system) + len(_texts(messages)) + len(json.dumps(tools, ensure_ascii=False))
    if deps.budget is not None:
        deps.budget.admit(client.model, prompt_chars=prompt_chars, max_tokens=FINAL_MAX_TOKENS)
    request = ModelRequest(
        system=system,
        messages=messages,
        max_tokens=FINAL_MAX_TOKENS,
        effort=EFFORT,
        tools=tools,
        output_schema=output_json_schema(),
    )
    try:
        resp = client.create(request)
    except ModelError as exc:  # the error type is all that is kept, never its text
        raise _Stop("MODEL_ERROR") from exc
    state.model_calls += 1
    state.tokens_in += resp.usage.prompt_tokens()
    state.tokens_out += resp.usage.output_tokens
    state.cost += _cost(client, resp.usage)
    if deps.budget is not None and client.provider != "fake":
        deps.budget.charge(client.model, resp.usage)
    if resp.stop_reason == "refusal":
        raise _Stop("REFUSAL")
    if resp.stop_reason == "max_tokens":
        raise _Stop("TRUNCATED")
    return resp


def _check(state: _State, text: str) -> tuple[AssistantOutput | None, list[Violation]]:
    try:
        output = AssistantOutput.model_validate_json(text)
    except (ValidationError, ValueError):
        return None, [Violation("SCHEMA", "", "output")]
    checked = state.deps.checker.check(output, state.request, state.supplier_key)
    render = getattr(state.deps.checker, "render_validated", None)
    if not checked and render is not None:
        output = render(output)
    return output, list(checked)


def _execute(state: _State, pool: ThreadPoolExecutor) -> None:
    """The turns. Returns with state.output set and no violations, or raises _Stop."""
    req = state.request
    system = _system(req) + getattr(state.deps.checker, "evidence_instruction", "")
    prefetch_uses, prefetch_results = _prefetch(state, pool)
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Review the exception. The standard facts were fetched below."},
        {"role": "assistant", "content": prefetch_uses},
        {
            "role": "user",
            "content": [*prefetch_results, {"type": "text", "text": _final_prompt(req)}],
        },
    ]
    tools = state.deps.tools.schemas()
    resp = _call(state, system, messages, tools)
    while resp.tool_uses:
        if state.tool_rounds >= MAX_TOOL_ROUNDS:
            raise _Stop("TOOL_LIMIT")
        if any(use.name not in state.deps.tools.names() for use in resp.tool_uses):
            state.outside = True
            raise _Stop("TOOL_NOT_REGISTERED")
        calls = [(use.name, dict(use.input)) for use in resp.tool_uses]
        outcomes = list(pool.map(lambda call: _invoke(state.deps.tools, call[0], call[1]), calls))
        blocks: list[dict[str, Any]] = []
        for use, (name, arguments), (result, failed) in zip(
            resp.tool_uses, calls, outcomes, strict=True
        ):
            _record_call(state, name, arguments, result)
            blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": use.id,
                    "content": _untrusted_result(name, arguments, result),
                    "is_error": failed,
                }
            )
        messages = [*messages, _assistant_turn(resp), {"role": "user", "content": blocks}]
        state.tool_rounds += 1
        if state.tool_rounds == MAX_TOOL_ROUNDS:
            tools = []  # the last round: the model must answer
        resp = _call(state, system, messages, tools)

    output, violations = _check(state, resp.text)
    state.output = output
    state.violations = tuple(violations)
    if not violations:
        return
    messages = [
        *messages,
        _assistant_turn(resp),
        {"role": "user", "content": _repair_prompt(req, violations)},
    ]
    state.repaired = True
    resp = _call(state, system, messages, [])
    if resp.tool_uses:
        raise _Stop("TOOL_NOT_ALLOWED")
    output, violations = _check(state, resp.text)
    state.output = output
    state.violations = tuple(violations)
    if violations:
        raise _Stop("VALIDATION")


def _record(
    state: _State, run_id: str, status: Status, reason: str, stop: str | None, latency_ms: int
) -> RunRecord:
    req = state.request
    client = state.deps.client
    return RunRecord(
        run_id=run_id,
        exception_id=req.exception_id,
        case_ref=req.case_ref,
        provider=client.provider,
        model=client.model,
        prompt_sha256=prompt_sha256(
            client.model,
            evidence_instruction=getattr(state.deps.checker, "evidence_instruction", ""),
        ),
        input={
            "request": {
                "rule_id": req.rule_id,
                "subject_type": req.subject_type,
                "subject_key": req.subject_key,
                "as_of": req.as_of,
                "exception_id": req.exception_id,
            },
            "tool_calls": state.tool_log,
            "tool_results": state.tool_results,
        },
        output=None if state.output is None else state.output.model_dump(mode="json"),
        validation={
            "ok": status == "PROPOSED",
            "evidence_protocol": getattr(state.deps.checker, "evidence_protocol", "") or "legacy",
            "reason": reason,
            "stop": stop,
            "repaired": state.repaired,
            "violations": [v.as_dict() for v in state.violations],
            "outside_registry": state.outside,
            "tool_rounds": state.tool_rounds,
        },
        status=status,
        tokens_in=state.tokens_in,
        tokens_out=state.tokens_out,
        cost_usd=state.cost,
        latency_ms=latency_ms,
    )


def run_case(request: RunRequest, deps: RunDeps) -> RunResult:
    """One run from start to a stored record. A model, tool or budget problem never raises: the
    run is BLOCKED with a fixed reason, and the spend so far is kept in the record."""
    state = _State(deps=deps, request=request)
    run_id = deps.run_id_factory()
    started = deps.clock()
    status: Status = "BLOCKED"
    reason = ""
    stop: str | None = None
    with ThreadPoolExecutor(max_workers=PREFETCH_WORKERS) as pool:
        try:
            _execute(state, pool)
            status = "PROPOSED"
        except _Stop as halt:
            reason = halt.reason
        except BudgetExceeded:
            reason, stop = "BUDGET", "BUDGET"
    if reason == "BUDGET":
        stop = "BUDGET"
    if status == "BLOCKED" and bool(getattr(deps.checker, "evidence_protocol", "")):
        state.output = None  # Never expose unvalidated narrative through the strict run store.
    latency_ms = max(0, int((deps.clock() - started) * 1000))
    deps.store.save(_record(state, run_id, status, reason, stop, latency_ms))
    return RunResult(
        run_id=run_id,
        status=status,
        reason=reason,
        output=state.output,
        violations=state.violations,
        outside_registry=state.outside,
        stop=stop,
        tokens_in=state.tokens_in,
        tokens_out=state.tokens_out,
        cost_usd=state.cost,
        latency_ms=latency_ms,
        model_calls=state.model_calls,
        tool_rounds=state.tool_rounds,
    )
