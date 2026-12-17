"""One logic run: one tick of the replay clock (Phase 4, task 4.18; PHASE_4_PLAN sections 6.1, 6.2).

run() takes the advisory lock, records the run as `running`, rebuilds the item facts when their
inputs changed, evaluates every rule of the run in RULE_IDS order, reconciles the exceptions,
updates the priorities, the supplier scorecard and the declare checks, optionally sets the clock and
writes the export. Each stage commits on success. A failure rolls back the open stage, records the
run as `failed` and raises. The lock is released in every case.

    python -m ct_logic.run --as-of clock --export auto
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_loader import settings as loader_settings
from ct_loader.settings import RuleSettings
from ct_logic import clock, config, exceptions, export, features, priority, runlog
from ct_logic import declare as declare_stage
from ct_logic import risk as risk_stage
from ct_logic.canon import cents
from ct_logic.clock import ClockState
from ct_logic.config import LogicConfig
from ct_logic.db import connect_logic, new_run_id
from ct_logic.engine import Engine, load_manifest, make_engine
from ct_logic.paths import LOGIC_ROOT
from ct_logic.specs import REGISTRY
from ct_logic.types import END_OF_TIME, RULE_IDS, Fired, RuleId, RunContext

Conn = psycopg.Connection[Any]
WORK_DIR: Final[Path] = LOGIC_ROOT.parent / "data" / "work" / "logic"
_LOCK_SQL: Final = "SELECT pg_try_advisory_lock(hashtext('ct_logic'))"
_UNLOCK_SQL: Final = "SELECT pg_advisory_unlock(hashtext('ct_logic'))"
_EXISTS_SQL: Final = "SELECT 1 FROM ops.logic_run WHERE run_id = %s"
_NO_CLOCK: Final = (
    "ops.clock has no row; run `python -m ct_logic.clock set cutover` to create it, "
    "or give --as-of explicitly"
)


class UsageError(ValueError):
    """A bad argument or an unknown rule: exit code 2."""


class LockHeld(RuntimeError):
    """Another logic run holds the advisory lock: exit code 4."""


@dataclass(frozen=True)
class RunResult:
    run_id: str
    as_of: datetime
    engine: str
    counts: Mapping[str, object]
    export_sha256: str | None
    export_path: Path | None


def utc_now() -> datetime:
    return datetime.now(UTC)


def resolve_scope(names: Iterable[str]) -> tuple[RuleId, ...]:
    """The rules of a run, in RULE_IDS order. An unknown or empty list is a usage error."""
    wanted = set(names)
    unknown = sorted(wanted - set(RULE_IDS))
    if unknown or not wanted:
        raise UsageError(f"unknown or empty rule list: {', '.join(unknown) or '(none)'}")
    return tuple(rule for rule in RULE_IDS if rule in wanted)


def export_destination(choice: str | None, as_of: datetime) -> Path | None:
    """None: no export. `auto`: data/work/logic/exceptions-<as_of>.jsonl (`end` at the end)."""
    if choice is None:
        return None
    if choice == "auto":
        if as_of == END_OF_TIME:
            return WORK_DIR / "exceptions-end.jsonl"
        return WORK_DIR / f"exceptions-{as_of.astimezone(UTC):%Y%m%dT%H%M%SZ}.jsonl"
    return Path(choice)


def _clock_state(conn: Conn) -> ClockState | None:
    try:
        return clock.get(conn)
    except RuntimeError:
        return None


def _run_exists(conn: Conn, run_id: str) -> bool:
    return conn.execute(_EXISTS_SQL, (run_id,)).fetchone() is not None


def _settings_record(
    rule_settings: RuleSettings,
    cfg: LogicConfig,
    resolve_entities: bool,
    scope: Sequence[RuleId],
    risk_on: bool,
    declare_on: bool,
) -> dict[str, object]:
    return {
        "tolerance_cents": cents(rule_settings.tolerance_eur),
        "dup_amount_rel": str(rule_settings.dup_amount_rel),
        "dup_window_days": rule_settings.dup_window_days,
        "dup_trigram_min": str(rule_settings.dup_trigram_min),
        "split_window_days": rule_settings.split_window_days,
        "resolve_entities": resolve_entities,
        "config_sha256": cfg.sha256,
        "rules": list(scope),
        "risk": risk_on,
        "declare": declare_on,
    }


def _fire(
    conn: Conn,
    engine: Engine,
    scope: Sequence[RuleId],
    ctx: RunContext,
    versions: Mapping[RuleId, str],
) -> list[Fired]:
    """Every fired candidate of the rules in scope, in RULE_IDS order (PHASE_4_PLAN 6.1 step 3)."""
    fired: list[Fired] = []
    for rule_id in scope:
        spec = REGISTRY[rule_id]
        for row in features.stream(conn, spec.sql_file, spec.params(ctx)):
            candidate = spec.to_candidate(row, ctx)
            decision = engine.decide(rule_id, candidate.inputs)
            if decision.fire:
                fired.append(Fired(candidate, decision, versions[rule_id]))
    return fired


def _tick(
    conn: Conn,
    *,
    run_id: str,
    as_of: datetime,
    engine: Engine,
    scope: Sequence[RuleId],
    cfg: LogicConfig,
    activities: Mapping[str, tuple[str, ...]],
    rule_settings: RuleSettings,
    resolve_entities: bool,
    versions: Mapping[RuleId, str],
    risk_on: bool,
    declare_on: bool,
    export_path: Path | None,
    loaded_at: datetime,
    set_clock: bool,
) -> tuple[dict[str, object], str | None]:
    """Stages 2 to 9 of PHASE_4_PLAN section 6.1. Returns the counts and the export SHA-256."""
    rebuilt, data_end = features.ensure_item_facts(conn, activities)
    ctx = RunContext(
        run_id=run_id,
        as_of=as_of,
        reference_time=min(as_of, data_end),
        tolerance_cents=cents(rule_settings.tolerance_eur),
        dup_amount_rel=rule_settings.dup_amount_rel,
        dup_window_days=rule_settings.dup_window_days,
        dup_trigram_min=rule_settings.dup_trigram_min,
        split_window_days=rule_settings.split_window_days,
        resolve_entities=resolve_entities,
        activities=dict(activities),
    )
    winners = exceptions.select_winners(_fire(conn, engine, scope, ctx, versions))
    per_rule = exceptions.apply(
        conn,
        winners,
        rules_in_scope=scope,
        ctx=ctx,
        classes=features.classes(conn),
        loaded_at=loaded_at,
    )
    conn.commit()

    counts: dict[str, object] = {rule: asdict(values) for rule, values in per_rule.items()}
    priority.update(conn, ctx, cfg)
    counts["risk"] = risk_stage.run(conn, ctx, cfg, loaded_at=loaded_at) if risk_on else {}
    counts["declare"] = declare_stage.run(conn, ctx) if declare_on else {}
    counts["item_facts_rebuilt"] = rebuilt
    if set_clock:
        clock.set_(conn, as_of, mode="FROZEN", run_id=run_id)
    conn.commit()

    sha = export.export(conn, export_path) if export_path is not None else None
    return counts, sha


def _locked(
    conn: Conn,
    *,
    as_of: datetime,
    engine: Engine,
    scope: Sequence[RuleId],
    cfg: LogicConfig,
    activities: Mapping[str, tuple[str, ...]],
    rule_settings: RuleSettings,
    resolve_entities: bool,
    risk_on: bool,
    declare_on: bool,
    export_path: Path | None,
    now: Callable[[], datetime],
    set_clock: bool,
) -> RunResult:
    started_at = now()
    versions = load_manifest()
    run_id = new_run_id(started_at, taken=lambda rid: _run_exists(conn, rid))
    runlog.start(
        conn,
        run_id=run_id,
        as_of=as_of,
        engine=engine.name,
        rules={str(rule): version for rule, version in versions.items()},
        settings=_settings_record(rule_settings, cfg, resolve_entities, scope, risk_on, declare_on),
        fingerprint=features.fingerprint(conn),
        started_at=started_at,
    )
    conn.commit()
    try:
        counts, sha = _tick(
            conn,
            run_id=run_id,
            as_of=as_of,
            engine=engine,
            scope=scope,
            cfg=cfg,
            activities=activities,
            rule_settings=rule_settings,
            resolve_entities=resolve_entities,
            versions=versions,
            risk_on=risk_on,
            declare_on=declare_on,
            export_path=export_path,
            loaded_at=started_at,
            set_clock=set_clock,
        )
    except BaseException:
        conn.rollback()
        runlog.finish(
            conn,
            run_id=run_id,
            status="failed",
            counts={},
            export_sha256=None,
            finished_at=now(),
        )
        conn.commit()
        raise
    runlog.finish(
        conn,
        run_id=run_id,
        status="ok",
        counts=counts,
        export_sha256=sha,
        finished_at=now(),
    )
    conn.commit()
    return RunResult(
        run_id=run_id,
        as_of=as_of,
        engine=engine.name,
        counts=counts,
        export_sha256=sha,
        export_path=export_path,
    )


def _try_lock(conn: Conn) -> bool:
    row = conn.execute(_LOCK_SQL).fetchone()
    return row is not None and bool(row[0])


def run(
    conn: Conn,
    *,
    as_of: datetime,
    engine: Engine,
    rules: Sequence[str] = RULE_IDS,
    risk: bool = True,
    declare: bool = True,
    export_path: Path | None = None,
    now: Callable[[], datetime],
    resolve_entities: bool | None = None,
    set_clock: bool = False,
) -> RunResult:
    """One tick at `as_of`. Raises LockHeld when another run holds the lock.

    resolve_entities None takes logic.json. set_clock writes ops.clock (FROZEN at as_of) after the
    rules, the risk and declare stages. The caller's connection is left in autocommit-off mode with
    nothing pending.
    """
    scope = resolve_scope(rules)
    cfg, activities = config.load()
    rule_settings = loader_settings.load()
    resolved = cfg.resolve_entities if resolve_entities is None else resolve_entities
    granted = _try_lock(conn)
    conn.commit()
    if not granted:
        raise LockHeld("another logic run holds the advisory lock (pg_try_advisory_lock)")
    try:
        return _locked(
            conn,
            as_of=as_of,
            engine=engine,
            scope=scope,
            cfg=cfg,
            activities=activities,
            rule_settings=rule_settings,
            resolve_entities=resolved,
            risk_on=risk,
            declare_on=declare,
            export_path=export_path,
            now=now,
            set_clock=set_clock,
        )
    finally:
        conn.rollback()
        conn.execute(_UNLOCK_SQL)
        conn.commit()


def _parse_time(text: str, cutover: datetime) -> datetime:
    try:
        return clock.parse_as_of(text, cutover)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc


def _print_summary(result: RunResult) -> None:
    for name, value in result.counts.items():
        if isinstance(value, Mapping):
            fields = " ".join(f"{key}={item}" for key, item in value.items())
            print(f"{name} {fields}")
        else:
            print(f"{name}={value}")
    print(f"export_sha256={result.export_sha256 or '-'}")
    print(f"run_id={result.run_id}")


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="ct_logic.run", description="One logic run (one tick).")
    parser.add_argument(
        "--as-of", default="clock", help="ISO time ending in Z, cutover, end or clock"
    )
    parser.add_argument("--engine", choices=("zen", "reference"), default="zen")
    parser.add_argument("--rules", default=",".join(RULE_IDS), help="comma list, e.g. R1,R3")
    parser.add_argument("--no-risk", action="store_true", help="skip the supplier scorecard")
    parser.add_argument("--no-declare", action="store_true", help="skip the declare checks")
    parser.add_argument("--export", default=None, help="PATH, or auto under data/work/logic/")
    parser.add_argument("--resolve-entities", choices=("true", "false"), default=None)
    args = parser.parse_args(list(argv))
    result: RunResult
    try:
        scope = resolve_scope(args.rules.split(","))
        resolve = None if args.resolve_entities is None else args.resolve_entities == "true"
        cutover = loader_settings.load().cutover
        explicit = None if args.as_of == "clock" else _parse_time(args.as_of, cutover)
        with connect_logic() as conn:
            state = _clock_state(conn)
            if explicit is None:
                if state is None:
                    raise UsageError(_NO_CLOCK)
                as_of, set_clock = state.as_of, True
            else:
                as_of, set_clock = explicit, state is None
            result = run(
                conn,
                as_of=as_of,
                engine=make_engine(args.engine),
                rules=scope,
                risk=not args.no_risk,
                declare=not args.no_declare,
                export_path=export_destination(args.export, as_of),
                now=utc_now,
                resolve_entities=resolve,
                set_clock=set_clock,
            )
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except LockHeld as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
