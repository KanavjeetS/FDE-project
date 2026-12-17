"""The pm4py conformance lab (Phase 4, task 4.16; PHASE_4_PLAN sections 7.1 and L28).

For one flow: the top-N variants of its item traces by frequency (ties by the variant text), the
token-replay fitness of each variant against the flow's reference net (nets.py), and its alignment
with a time limit per trace. The report is written as data/work/conformance/<flow>.json with sorted
keys. The lab is teaching material, not a control (L28); pm4py is imported here and in nets.py only.

The traces come from the logic database (fetch_traces), labelled with the four flow
steps: po_create (the po_create role), GR (the goods receipt activity), invoice (the invoice
role) and clear (the clear role). Other activities are ignored. The CLI reads the logic
configuration and connects as ct_logic only when it runs; the library functions take plain data.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pm4py.algo.conformance.alignments.petri_net import algorithm as alignments
from pm4py.algo.conformance.tokenreplay import algorithm as token_replay
from pm4py.objects.log.obj import Event, EventLog, Trace

from ct_conformance import nets

ACTIVITY_KEY: Final = "concept:name"
GOODS_RECEIPT: Final = "Record Goods Receipt"  # the literal of PHASE_4_PLAN section 3.11
REPO_ROOT: Final = Path(__file__).resolve().parents[4]
DEFAULT_OUT: Final = REPO_ROOT / "data" / "work" / "conformance"
DEFAULT_VARIANTS: Final = 10
DEFAULT_TIME_LIMIT: Final = 10.0
_PLACES: Final = 6

_TRACES_SQL: Final = """
SELECT f.item_id, pe.activity
FROM feat.item_facts AS f
JOIN ont.event_object AS eo ON eo.object_key = f.item_id AND eo.qualifier = 'item'
JOIN ont.process_event AS pe ON pe.id = eo.event_id
WHERE f.flow_type = %(flow)s AND pe.activity = ANY(%(names)s)
ORDER BY f.item_id COLLATE "C", pe.occurred_at, pe.id COLLATE "C"
"""


@dataclass(frozen=True)
class Variant:
    """One distinct sequence of flow steps and how often it occurs."""

    labels: tuple[str, ...]
    count: int

    @property
    def text(self) -> str:
        return ">".join(self.labels)


def variants(traces: Iterable[Sequence[str]], top: int) -> list[Variant]:
    """The `top` most frequent variants; ties are ordered by the variant text."""
    counts = Counter(tuple(trace) for trace in traces)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], ">".join(item[0])))
    return [Variant(labels=labels, count=count) for labels, count in ranked[:top]]


def _trace(labels: Sequence[str]) -> Trace:
    return Trace([Event({ACTIVITY_KEY: label}) for label in labels])


def _round(value: Any) -> float:
    return round(float(value), _PLACES)


def analyse(
    flow: str,
    traces: Sequence[Sequence[str]],
    *,
    top: int,
    time_limit: float,
) -> dict[str, Any]:
    """The lab report of one flow: token-replay and alignment fitness of the top variants."""
    model = nets.flow_net(flow)
    ranked = variants(traces, top)
    rows: list[dict[str, Any]] = []
    if ranked:
        log = EventLog([_trace(variant.labels) for variant in ranked])
        replayed = token_replay.apply(log, model.net, model.initial, model.final)
        for variant, replay in zip(ranked, replayed, strict=True):
            ali = alignments.apply_trace(
                _trace(variant.labels),
                model.net,
                model.initial,
                model.final,
                parameters={alignments.Parameters.PARAM_MAX_ALIGN_TIME_TRACE: time_limit},
            )
            timed_out = ali is None
            rows.append(
                {
                    "variant": variant.text,
                    "count": variant.count,
                    "token_fitness": _round(replay["trace_fitness"]),
                    "alignment_fitness": None if ali is None else _round(ali["fitness"]),
                    "alignment_cost": None if ali is None else int(ali["cost"]),
                    "timed_out": timed_out,
                }
            )
    return {
        "flow": flow,
        "traces": len(traces),
        "top": top,
        "time_limit_seconds": time_limit,
        "variants": rows,
    }


def write_report(report: Mapping[str, Any], out_dir: Path) -> Path:
    """Write data/work/conformance/<flow>.json (sorted keys, two-space indent, final newline)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{report['flow']}.json"
    path.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def traces_from_rows(
    rows: Iterable[tuple[str, str]],
    roles: Mapping[str, Sequence[str]],
    *,
    goods_receipt: str,
) -> dict[str, list[str]]:
    """Label (item, activity) rows, in the order given, with the four flow steps.

    Activities that are not a step are dropped. An item with no step has no trace.
    """
    labels: dict[str, str] = {}
    for role, label in (("po_create", "po_create"), ("invoice", "invoice"), ("clear", "clear")):
        for name in roles.get(role, ()):
            labels[name] = label
    labels[goods_receipt] = "GR"
    traces: dict[str, list[str]] = {}
    for item_id, activity in rows:
        step = labels.get(activity)
        if step is not None:
            traces.setdefault(item_id, []).append(step)
    return traces


def fetch_traces(
    conn: Any,
    flow: str,
    roles: Mapping[str, Sequence[str]],
    *,
    goods_receipt: str = GOODS_RECEIPT,
) -> dict[str, list[str]]:
    """The labelled traces of one flow's items, read with the given DB-API connection."""
    names = sorted(
        {name for role in ("po_create", "invoice", "clear") for name in roles.get(role, ())}
        | {goods_receipt}
    )
    fetched = conn.execute(_TRACES_SQL, {"flow": flow, "names": names}).fetchall()
    return traces_from_rows(
        ((str(row[0]), str(row[1])) for row in fetched),
        roles,
        goods_receipt=goods_receipt,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="conformance-lab", description=__doc__.splitlines()[0])
    parser.add_argument("--flow", required=True, choices=nets.FLOWS)
    parser.add_argument("--variants", type=int, default=DEFAULT_VARIANTS)
    parser.add_argument("--time-limit", type=float, default=DEFAULT_TIME_LIMIT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Exit codes: 0 ok, 1 failure, 2 usage (argparse)."""
    args = _parser().parse_args(argv)
    # The CLI alone needs the logic configuration and the database (ct_logic, as ct_logic role).
    from ct_logic import config
    from ct_logic.db import connect_logic

    try:
        _, roles = config.load()
        conn = connect_logic()
        try:
            traces = fetch_traces(conn, args.flow, roles)
        finally:
            conn.rollback()
            conn.close()
        report = analyse(
            args.flow,
            list(traces.values()),
            top=args.variants,
            time_limit=args.time_limit,
        )
        path = write_report(report, args.out)
    except Exception as exc:
        print(f"conformance-lab: {type(exc).__name__}: {exc}")
        return 1
    print(f"{args.flow}: {report['traces']} traces, {len(report['variants'])} variants -> {path}")
    return 0


__all__ = [
    "DEFAULT_OUT",
    "GOODS_RECEIPT",
    "Variant",
    "analyse",
    "fetch_traces",
    "main",
    "traces_from_rows",
    "variants",
    "write_report",
]
