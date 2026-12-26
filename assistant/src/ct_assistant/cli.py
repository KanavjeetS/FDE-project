"""Command line of the assistant (PHASE_7_PLAN D14; make assistant-run).

    python -m ct_assistant.cli run --exception EXC_ID
    python -m ct_assistant.cli review show RUN_ID
    python -m ct_assistant.cli review approve RUN_ID --person NAME [--send]
    python -m ct_assistant.cli review edit RUN_ID --person NAME --edits FILE.json [--send]
    python -m ct_assistant.cli review reject RUN_ID --person NAME --note TEXT

`run` never approves or sends anything: it proposes. Only `review` decides, and only a named
person's command reaches the action service (review.py). Exit codes: 0 done; 1 refused or blocked;
2 usage or configuration error. Nothing printed holds a key, a token or a connection string.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_assistant import review as review_mod
from ct_assistant import run as run_mod
from ct_assistant import wiring
from ct_assistant.config import ConfigError, Settings
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.model.select import select_client
from ct_assistant.store import RunStore

EXIT_OK: Final = 0
EXIT_REFUSED: Final = 1
EXIT_USAGE: Final = 2
_EXCEPTION_ID: Final = re.compile(r"exc\.(r[1-8]|dq1)\.(.+)")
_RUN_ID: Final = re.compile(r"ar-[0-9a-f]{24}")
_VERBS: Final = ("approve", "edit", "reject")


class UsageError(ValueError):
    """A bad command line or input file. The message names what is wrong, never a value."""


def parse_exception(exception_id: str) -> tuple[str, str]:
    """The rule and the subject key of an exception id (exc.<rule>.<subject key>)."""
    match = _EXCEPTION_ID.fullmatch(exception_id)
    if match is None:
        raise UsageError("the exception id must look like exc.r1.<subject key>")
    return match.group(1).upper(), match.group(2)


@dataclass(frozen=True)
class Services:
    """What the commands use. The live set is built from the environment; tests pass fakes."""

    store: RunStore
    actions: Callable[[], review_mod.ActionsClient]
    erp: review_mod.ErpNames
    run_exception: Callable[[str], run_mod.RunResult]


def run_exception_live(settings: Settings, store: RunStore, exception_id: str) -> run_mod.RunResult:
    """One run on a live exception: the model, the read-only tools and the validator are real."""
    rule_id, subject_key = parse_exception(exception_id)
    db = wiring.tool_db(settings)
    as_of = wiring.read_as_of(db)
    client, decision = select_client(settings)
    print(json.dumps({"event": "model", **decision.log_fields()}, sort_keys=True), file=sys.stderr)
    deps = run_mod.RunDeps(
        client=client,
        tools=wiring.tools_for(settings, subject_key=subject_key),
        checker=wiring.ValidatorChecker(db, settings.rules_dir),
        store=store,
        budget=EvalBudget(settings.eval_budget_usd),
    )
    request = run_mod.RunRequest(
        rule_id=rule_id,
        rule_reason=f"rule {rule_id}, as defined in logic/rules",
        subject_type=wiring.subject_type_of(subject_key),
        subject_key=subject_key,
        as_of=as_of,
        exception_id=exception_id,
    )
    return run_mod.run_case(request, deps)


def live_services(environ: Mapping[str, str]) -> Services:
    settings = Settings.from_env(environ)
    store = wiring.run_store(settings)
    db = wiring.tool_db(settings)
    return Services(
        store=store,
        actions=lambda: review_mod.client_from_env(environ),
        erp=wiring.PgErpNames(db),
        run_exception=lambda exception_id: run_exception_live(settings, store, exception_id),
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ct_assistant.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="propose an action for one exception (decides nothing)")
    run_p.add_argument("--exception", required=True)
    review_p = sub.add_parser("review", help="a named person decides on a proposed run")
    review_sub = review_p.add_subparsers(dest="verb", required=True)
    show_p = review_sub.add_parser("show", help="print a proposed run for reading")
    show_p.add_argument("run_id")
    for verb in _VERBS:
        vp = review_sub.add_parser(verb)
        vp.add_argument("run_id")
        vp.add_argument("--person", required=True)
        if verb == "edit":
            vp.add_argument("--edits", required=True, help="a JSON object of the fields to change")
        if verb == "reject":
            vp.add_argument("--note", required=True)
        if verb in ("approve", "edit"):
            vp.add_argument(
                "--send", action="store_true", help="for a supplier query: send, not draft"
            )
    return parser


def _edits(path: str) -> dict[str, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UsageError("the edits file must be readable JSON") from exc
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise UsageError("the edits file must be a JSON object of text values")
    return {str(k): v for k, v in data.items()}


def _show(run: Any) -> str:
    output = run.output if isinstance(run.output, dict) else {}
    action = output.get("proposed_action", {}) if isinstance(output, dict) else {}
    draft = output.get("draft_email")
    lines = [
        f"run {run.run_id}: {run.status} (exception {run.exception_id or 'none'})",
        f"diagnosis: {output.get('diagnosis', '')}",
        f"proposed action: {action.get('type', '')} on {action.get('target_key', '')}",
        f"params: {json.dumps(action.get('params', {}), ensure_ascii=False, sort_keys=True)}",
    ]
    if isinstance(draft, dict):
        lines.append(f"draft to {draft.get('to_supplier_key', '')}: {draft.get('subject', '')}")
        lines.append(str(draft.get("body", "")))
    missing = output.get("missing_information") or []
    if missing:
        lines.append("missing: " + "; ".join(str(item) for item in missing))
    return "\n".join(lines)


def _review(args: argparse.Namespace, services: Services) -> int:
    if args.verb == "show":
        run = services.store.get(args.run_id)
        if run is None:
            print("refused: RUN_NOT_FOUND", file=sys.stderr)
            return EXIT_REFUSED
        print(_show(run))
        if run.status in {"DISPATCH_PENDING", "DISPATCH_REFUSED"}:
            reservation = services.store.dispatch(run.run_id)
            if reservation is not None:
                print(
                    f"dispatch: {reservation.state} attempt={reservation.attempt} "
                    f"reason={reservation.reason}"
                )
        return EXIT_OK
    edits = _edits(args.edits) if args.verb == "edit" else None
    decision = review_mod.Decision(
        run_id=args.run_id,
        person=args.person,
        verdict=args.verb,
        edits=edits,
        note=getattr(args, "note", None),
        send=bool(getattr(args, "send", False)),
    )
    outcome = review_mod.decide(
        decision, store=services.store, actions=services.actions(), erp_names=services.erp
    )
    detail = f" of_action_id={outcome.of_action_id}" if outcome.of_action_id else ""
    if outcome.status == "REFUSED":
        print(f"refused: {outcome.reason}")
        return EXIT_REFUSED
    print(f"{outcome.status.lower()}: run {outcome.run_id}{detail}")
    if outcome.status in {"DISPATCH_PENDING", "DISPATCH_REFUSED"}:
        print(f"dispatch: {outcome.reason or 'RECONCILIATION_REQUIRED'}")
        return EXIT_REFUSED
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    services: Services | None = None,
) -> int:
    """Entry point. `services` is injected by tests; the default is the live set from `environ`."""
    args = _parser().parse_args(argv)
    try:
        live = services if services is not None else live_services(_environ(environ))
        if args.command == "run":
            parse_exception(args.exception)
            result = live.run_exception(args.exception)
            print(
                f"run {result.run_id}: {result.status}"
                + (f" ({result.reason})" if result.reason else "")
            )
            return EXIT_OK if result.status == "PROPOSED" else EXIT_REFUSED
        if not _RUN_ID.fullmatch(args.run_id):
            raise UsageError("the run id must look like ar-<24 hex characters>")
        if args.verb in _VERBS and not review_mod.valid_person(args.person):
            raise UsageError("the person must be a lower-case name such as analyst.one")
        return _review(args, live)
    except psycopg.Error:
        # A commit reply may have been lost after action submission. Do not print SQL details,
        # suggest a new action ID, or claim refusal. Inspect durable status before human retry.
        print("error: DATABASE_UNAVAILABLE; inspect review status before retry", file=sys.stderr)
        return EXIT_REFUSED
    except (UsageError, ConfigError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


def _environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


if __name__ == "__main__":
    raise SystemExit(main())
