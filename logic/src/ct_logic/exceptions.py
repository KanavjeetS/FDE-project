"""The exception writer (Phase 4, task 4.9; PHASE_4_PLAN section 6.2).

select_winners keeps one fired candidate per (rule, subject). apply() reconciles the winners with
ont.exception by the transition table of section 6.2: it opens, updates, resolves and reopens rows,
writes the changed rows through the loader's upsert helpers, and records the detail of every fired
exception, the resolution of every engine-resolved one, and one event per transition.

The writer never reaches ERPNext: it writes ont.exception and the ops tables only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import psycopg

from ct_dataplane.bridge.keys import make_key
from ct_loader.upsert import ORG_ID, copy_rows, hash_row, merge, temp_like
from ct_logic.canon import canonical, sha256_text
from ct_logic.types import RULE_IDS, SEVERITY_RANK, Candidate, Fired, RuleId, RunContext

Conn = psycopg.Connection[Any]

OPEN: Final = "OPEN"
RESOLVED_STATUS: Final = "RESOLVED"
OPENED: Final = "OPENED"
UPDATED: Final = "UPDATED"
RESOLVED: Final = "RESOLVED"
REOPENED: Final = "REOPENED"
ACTIVE: Final = frozenset({"OPEN", "ASSIGNED", "SNOOZED"})
SYNTHETIC_CLASSES: Final = frozenset({"synthetic", "assigned_for_teaching"})
SUBJECT_TO_COLUMN: Final[Mapping[str, str]] = {
    "invoice": "invoice_id",
    "po_item": "po_item_id",
    "purchase_order": "purchase_order_id",
}
SUBJECT_COLUMNS: Final[tuple[str, ...]] = ("invoice_id", "po_item_id", "purchase_order_id")
EXCEPTION_COLUMNS: Final[tuple[str, ...]] = (
    "id",
    "_src_system",
    "_src_record_id",
    "_load_id",
    "_loaded_at",
    "_ont_hash",
    "org_id",
    "rule_id",
    "rule_version",
    "status",
    "severity",
    "subject_key",
    "value_at_risk_eur",
    "invoice_id",
    "po_item_id",
    "purchase_order_id",
    "supplier_id",
)
_CURRENT_COLUMNS: Final[tuple[str, ...]] = (
    "id",
    "_src_system",
    "_src_record_id",
    "org_id",
    "rule_id",
    "rule_version",
    "status",
    "severity",
    "subject_key",
    "value_at_risk_eur",
    "invoice_id",
    "po_item_id",
    "purchase_order_id",
    "supplier_id",
    "resolved_by",
    "features_sha256",
    "has_detail",
)
_CURRENT_SQL: Final = (
    "SELECT e.id, e._src_system, e._src_record_id, e.org_id, e.rule_id, e.rule_version, e.status, "
    "e.severity, e.subject_key, e.value_at_risk_eur, e.invoice_id, e.po_item_id, "
    "e.purchase_order_id, e.supplier_id, d.resolved_by, d.features_sha256, "
    "(d.exception_id IS NOT NULL) AS has_detail "
    "FROM ont.exception AS e LEFT JOIN ops.exception_detail AS d ON d.exception_id = e.id "
    'WHERE e.rule_id = ANY(%s::text[]) ORDER BY e.id COLLATE "C"'
)
_DETAIL_COLUMNS: Final[tuple[str, ...]] = (
    "exception_id",
    "rule_id",
    "rule_version",
    "subject_type",
    "subject_key",
    "item_id",
    "po_id",
    "supplier_id",
    "reason",
    "features",
    "feature_classes",
    "evidence",
    "features_sha256",
    "relies_on_synthetic",
    "evidence_at",
    "recommended_action",
    "recommended_target",
    "first_fired_as_of",
    "last_fired_as_of",
    "last_run_id",
)
_JSON_COLUMNS: Final = frozenset({"features", "feature_classes", "evidence"})
_UPDATED_DETAIL: Final = tuple(
    name for name in _DETAIL_COLUMNS if name not in ("exception_id", "first_fired_as_of")
)
_DETAIL_PLACEHOLDERS: Final = ", ".join(
    "%s::jsonb" if name in _JSON_COLUMNS else "%s" for name in _DETAIL_COLUMNS
)
_DETAIL_SET: Final = ", ".join(f"{name} = EXCLUDED.{name}" for name in _UPDATED_DETAIL)
# A fired exception keeps its resolution fields unless the new status is OPEN (opened or reopened).
# The statements are built from code constants only; no value is formatted into them (S608 is a
# false positive here, as in the loader's merge_sql).
_DETAIL_COLS: Final = ", ".join(_DETAIL_COLUMNS)
_DETAIL_KEEP: Final = (
    f"INSERT INTO ops.exception_detail ({_DETAIL_COLS}) "  # noqa: S608
    f"VALUES ({_DETAIL_PLACEHOLDERS}) "
    f"ON CONFLICT (exception_id) DO UPDATE SET {_DETAIL_SET}"
)
_DETAIL_REOPEN: Final = (
    f"INSERT INTO ops.exception_detail ({_DETAIL_COLS}, resolved_as_of, resolved_by) "  # noqa: S608
    f"VALUES ({_DETAIL_PLACEHOLDERS}, NULL, NULL) "
    f"ON CONFLICT (exception_id) DO UPDATE SET {_DETAIL_SET}, "
    "resolved_as_of = NULL, resolved_by = NULL"
)


@dataclass(frozen=True)
class ExcCounts:
    fired: int
    opened: int
    updated: int
    resolved: int
    reopened: int
    unchanged: int


@dataclass(frozen=True)
class _Current:
    row: Mapping[str, Any]
    resolved_by: str | None
    features_sha256: str | None
    has_detail: bool


@dataclass(frozen=True)
class _Prepared:
    exception_id: str
    fired: Fired
    feature_classes: Mapping[str, str]

    @property
    def features_sha256(self) -> str:
        return sha256_text(canonical(self.fired.candidate.features))


def exception_id(rule_id: str, subject_key: str) -> str:
    """exc.<rule in lower case>.<subject key>, the id the loader's DQ1 rows already use."""
    return make_key("exc", rule_id.lower(), subject_key)


def subject_columns(subject_type: str, subject_key: str) -> dict[str, str | None]:
    """The subject column of ont.exception that holds the key; the other two are NULL."""
    column = SUBJECT_TO_COLUMN.get(subject_type)
    if column is None:
        raise ValueError(f"unknown subject type {subject_type!r}")
    return {name: (subject_key if name == column else None) for name in SUBJECT_COLUMNS}


def select_winners(fired: Iterable[Fired]) -> list[Fired]:
    """One fired candidate per (rule, subject): the highest severity, then the smallest rank.

    The result is sorted by (rule, subject key).
    """
    best: dict[tuple[str, str], Fired] = {}
    for item in fired:
        key = (item.candidate.rule_id, item.candidate.subject_key)
        current = best.get(key)
        if current is None or _order(item) < _order(current):
            best[key] = item
    return [best[key] for key in sorted(best)]


def _order(item: Fired) -> tuple[int, tuple[str, ...]]:
    return (-SEVERITY_RANK[item.decision.severity], item.candidate.rank)


def transition(
    current_status: str | None,
    resolved_by: str | None,
    has_detail: bool,
    fires: bool,
    changed: bool,
) -> tuple[str | None, str | None]:
    """The new status and the event of one exception (PHASE_4_PLAN section 6.2, row by row).

    `current_status` None means there is no ont.exception row. A status of None in the result means
    that no row is written. An event of None means that nothing is recorded.
    """
    if current_status is None:
        return (OPEN, OPENED) if fires else (None, None)
    if current_status in ACTIVE:
        if not fires:
            return RESOLVED_STATUS, RESOLVED
        if current_status == OPEN and not has_detail:
            return current_status, UPDATED  # the loader's DQ1 row is adopted
        return current_status, (UPDATED if changed else None)
    if current_status == RESOLVED_STATUS and (resolved_by == "engine" or not has_detail):
        if fires:
            return OPEN, REOPENED
        return current_status, None
    # DISMISSED, or RESOLVED by a user: the status is kept and the values follow the engine.
    if fires:
        return current_status, (UPDATED if changed else None)
    return current_status, None


def feature_classes(candidate: Candidate, classes: Mapping[tuple[str, str], str]) -> dict[str, str]:
    """Each feature's provenance class from ont.property. A missing source or row is an error."""
    mapped: dict[str, str] = {}
    for feature in sorted(candidate.features):
        source = candidate.feature_sources.get(feature)
        if source is None:
            raise ValueError(
                f"{candidate.rule_id} {candidate.subject_key}: no source for feature {feature!r}"
            )
        provenance = classes.get(source)
        if provenance is None:
            raise ValueError(
                f"no ont.property row for {source[0]}.{source[1]} "
                f"(feature {feature!r} of {candidate.rule_id} {candidate.subject_key})"
            )
        mapped[feature] = provenance
    return mapped


def relies_on_synthetic(classes_by_feature: Mapping[str, str]) -> bool:
    return any(value in SYNTHETIC_CLASSES for value in classes_by_feature.values())


def _money(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(Decimal("0.01"))


def _rule_id(value: str) -> RuleId:
    """A stored rule id, checked against the rule list (a row with an unknown rule is an error)."""
    for rule in RULE_IDS:
        if rule == value:
            return rule
    raise ValueError(f"unknown rule id {value!r} in ont.exception")


def _load_current(conn: Conn, scope: Sequence[str]) -> dict[str, _Current]:
    current: dict[str, _Current] = {}
    for values in conn.execute(_CURRENT_SQL, (list(scope),)).fetchall():
        row = dict(zip(_CURRENT_COLUMNS, values, strict=True))
        current[str(row["id"])] = _Current(
            row=row,
            resolved_by=row["resolved_by"],
            features_sha256=row["features_sha256"],
            has_detail=bool(row["has_detail"]),
        )
    return current


def _exception_row(
    fired: Fired | None,
    current: _Current | None,
    exc_id: str,
    status: str,
    ctx: RunContext,
    loaded_at: datetime,
) -> dict[str, object]:
    """The ont.exception row to write: from the winner when it fires, else from the stored row."""
    row: dict[str, object]
    if fired is not None:
        candidate = fired.candidate
        row = {
            "id": exc_id,
            "_src_system": "ct",
            "_src_record_id": f"{candidate.rule_id}.{candidate.subject_key}",
            "org_id": ORG_ID,
            "rule_id": candidate.rule_id,
            "rule_version": fired.rule_version,
            "severity": fired.decision.severity,
            "subject_key": candidate.subject_key,
            "value_at_risk_eur": candidate.value_at_risk_eur,
            **subject_columns(candidate.subject_type, candidate.subject_key),
        }
    else:
        if current is None:
            raise ValueError(f"no stored row to resolve for {exc_id}")
        row = {name: current.row[name] for name in EXCEPTION_COLUMNS if name in current.row}
    row["status"] = status
    row["_load_id"] = ctx.run_id
    row["_loaded_at"] = loaded_at
    row["_ont_hash"] = hash_row("Exception", row)
    return row


def apply(
    conn: Conn,
    winners: Sequence[Fired],
    *,
    rules_in_scope: Sequence[RuleId],
    ctx: RunContext,
    classes: Mapping[tuple[str, str], str],
    loaded_at: datetime,
) -> dict[RuleId, ExcCounts]:
    """Reconcile ont.exception with the winners of the rules in scope. Does not commit.

    Every feature class is resolved before any row is written, so a missing catalog row stops the
    run before it changes anything. ops.exception_event has one row per (exception, run), so one
    run applies once.
    """
    scope = tuple(rules_in_scope)
    prepared: dict[str, _Prepared] = {}
    for fired in winners:
        rule = fired.candidate.rule_id
        if rule not in scope:
            raise ValueError(f"winner for {rule}, which is not in the rules of this run")
        exc_id = exception_id(rule, fired.candidate.subject_key)
        if exc_id in prepared:
            raise ValueError(f"two winners for {exc_id}")
        prepared[exc_id] = _Prepared(
            exception_id=exc_id,
            fired=fired,
            feature_classes=feature_classes(fired.candidate, classes),
        )

    current = _load_current(conn, scope)
    tally: dict[str, dict[str, int]] = {
        rule: {"fired": 0, "opened": 0, "updated": 0, "resolved": 0, "reopened": 0, "unchanged": 0}
        for rule in scope
    }
    for item in prepared.values():
        tally[item.fired.candidate.rule_id]["fired"] += 1

    rows: list[tuple[object, ...]] = []
    events: list[tuple[object, ...]] = []
    details: list[tuple[bool, _Prepared]] = []
    resolved_ids: list[str] = []
    for exc_id in sorted(set(current) | set(prepared)):
        cur = current.get(exc_id)
        win = prepared.get(exc_id)
        if win is not None:
            rule = win.fired.candidate.rule_id
        elif cur is not None:
            rule = _rule_id(str(cur.row["rule_id"]))
        else:  # pragma: no cover - the union above has no third source
            continue
        changed = False
        if win is not None and cur is not None:
            changed = (
                cur.row["severity"] != win.fired.decision.severity
                or _money(cur.row["value_at_risk_eur"])
                != _money(win.fired.candidate.value_at_risk_eur)
                or cur.row["rule_version"] != win.fired.rule_version
                or cur.features_sha256 != win.features_sha256
            )
        status, event = transition(
            str(cur.row["status"]) if cur is not None else None,
            cur.resolved_by if cur is not None else None,
            cur.has_detail if cur is not None else False,
            win is not None,
            changed,
        )
        if status is None:
            continue
        if event is None:
            tally[rule]["unchanged"] += 1
        else:
            tally[rule][event.lower()] += 1
            written = _exception_row(
                win.fired if win is not None else None, cur, exc_id, status, ctx, loaded_at
            )
            rows.append(tuple(written.get(name) for name in EXCEPTION_COLUMNS))
            events.append(
                (
                    exc_id,
                    ctx.run_id,
                    event,
                    ctx.as_of,
                    status,
                    written["severity"],
                    written["value_at_risk_eur"],
                    _event_hash(win, cur),
                )
            )
            if event == RESOLVED:
                resolved_ids.append(exc_id)
        if win is not None:
            details.append((status == OPEN, win))

    with conn.cursor() as cursor:
        if rows:
            cursor.execute("DROP TABLE IF EXISTS pg_temp.tmp_ont_exception")
            temp = temp_like(cursor, "ont.exception")
            copy_rows(cursor, temp, EXCEPTION_COLUMNS, rows)
            merge(
                cursor,
                target="ont.exception",
                temp=temp,
                columns=EXCEPTION_COLUMNS,
                key="id",
                compare=("_ont_hash",),
            )
        for reopen, item in details:
            statement = _DETAIL_REOPEN if reopen else _DETAIL_KEEP
            cursor.execute(statement, _detail_values(item, ctx))
        if resolved_ids:
            cursor.executemany(
                "UPDATE ops.exception_detail SET resolved_as_of = %s, resolved_by = 'engine' "
                "WHERE exception_id = %s",
                [(ctx.as_of, exc_id) for exc_id in resolved_ids],
            )
        if events:
            cursor.executemany(
                "INSERT INTO ops.exception_event (exception_id, run_id, kind, as_of, status, "
                "severity, value_at_risk_eur, features_sha256) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                events,
            )

    return {
        _rule_id(rule): ExcCounts(
            fired=values["fired"],
            opened=values["opened"],
            updated=values["updated"],
            resolved=values["resolved"],
            reopened=values["reopened"],
            unchanged=values["unchanged"],
        )
        for rule, values in tally.items()
    }


def _event_hash(win: _Prepared | None, cur: _Current | None) -> str:
    """features_sha256 of an event: the winner's, else the stored one, else that of no features."""
    if win is not None:
        return win.features_sha256
    if cur is not None and cur.features_sha256:
        return cur.features_sha256
    return sha256_text(canonical({}))


def _detail_values(item: _Prepared, ctx: RunContext) -> tuple[object, ...]:
    """One ops.exception_detail row in _DETAIL_COLUMNS order."""
    candidate = item.fired.candidate
    values: dict[str, object] = {
        "exception_id": item.exception_id,
        "rule_id": candidate.rule_id,
        "rule_version": item.fired.rule_version,
        "subject_type": candidate.subject_type,
        "subject_key": candidate.subject_key,
        "item_id": candidate.item_id,
        "po_id": candidate.po_id,
        "supplier_id": candidate.supplier_id,
        "reason": item.fired.decision.reason,
        "features": canonical(candidate.features),
        "feature_classes": canonical(dict(item.feature_classes)),
        "evidence": canonical(candidate.evidence),
        "features_sha256": item.features_sha256,
        "relies_on_synthetic": relies_on_synthetic(item.feature_classes),
        "evidence_at": candidate.evidence_at,
        "recommended_action": candidate.recommended_action,
        "recommended_target": candidate.recommended_target,
        "first_fired_as_of": ctx.as_of,
        "last_fired_as_of": ctx.as_of,
        "last_run_id": ctx.run_id,
    }
    return tuple(values[name] for name in _DETAIL_COLUMNS)
