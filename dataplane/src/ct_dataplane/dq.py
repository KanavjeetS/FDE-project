"""The data-quality report, pure part (Phase 1, task 1.7; DESIGN sections 4 and 11).

The report flags and links; it never changes a value. A date of 26 Jan 1948 stays as the source
wrote it, with ts_quality = "pre_2018" beside it (CLAUDE.md: "Keep the dirt").

Checked here: versions per source, exact duplicates (one content hash at several locations),
near-duplicate links (MinHash with the numeric guard from dedup.py), dates before 2018 or after
load, tied timestamps (events that share a time within one XES case or on one OCEL object), dead
letters per connector, and versions stored without an ACL. A tie is flagged, never reordered.
Value mismatches need the typed stg tables, which come with the BPI loader (Phase 3). The HTML
lists them as not checked rather than implying they passed.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from ct_dataplane.cursor import SqlExecutor
from ct_dataplane.dedup import near_duplicate_links

PRE_2018 = "pre_2018"
FUTURE = "future"
CUTOFF = date(2018, 1, 1)
NOT_CHECKED = ("Value mismatches (needs the typed stg tables, Phase 3)",)
_DATE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_CSS = (
    "body{font-family:system-ui,sans-serif;margin:2rem;color:#1d1d1f}"
    "table{border-collapse:collapse;margin-bottom:1.5rem}"
    "th,td{border:1px solid #c7c7cc;padding:4px 8px;text-align:left;font-size:14px}"
    "th{background:#f2f2f7}"
    ".meta{color:#636366}"
    ".none{color:#636366;font-style:italic}"
)
_MANIFESTS_SQL = (
    "SELECT m.manifest_id, m.source_system, m.source_uri, m.content_hash, m.payload, "
    "(SELECT count(*) FROM raw.manifest_acl AS a WHERE a.manifest_id = m.manifest_id), "
    "m.ingested_at FROM raw.manifest AS m ORDER BY m.manifest_id"
)
_DEAD_LETTERS_SQL = (
    "SELECT connector, count(*) FROM ops.dead_letter GROUP BY connector ORDER BY connector"
)


@dataclass(frozen=True)
class ManifestRow:
    """One stored version (raw.manifest), with how many ACL rows it carries."""

    manifest_id: int
    source_system: str
    source_uri: str
    content_hash: str
    acl_count: int
    payload: Mapping[str, object] | None
    loaded_on: date | None = None


@dataclass(frozen=True)
class DeadLetterCount:
    connector: str
    count: int


@dataclass(frozen=True)
class DqInput:
    manifests: tuple[ManifestRow, ...]
    dead_letters: tuple[DeadLetterCount, ...]


@dataclass(frozen=True)
class SourceCount:
    source_system: str
    versions: int
    locations: int
    contents: int
    without_acl: int


@dataclass(frozen=True)
class ExactGroup:
    content_hash: str
    locations: tuple[str, ...]


@dataclass(frozen=True)
class NearLink:
    left: str
    right: str


@dataclass(frozen=True)
class DateFlag:
    location: str
    path: str
    value: str
    ts_quality: str


@dataclass(frozen=True)
class TieFlag:
    """Events that share one timestamp within a case (XES) or on one object (OCEL)."""

    location: str
    group: str
    timestamp: str
    count: int


@dataclass(frozen=True)
class DqReport:
    sources: tuple[SourceCount, ...]
    exact_groups: tuple[ExactGroup, ...]
    near_links: tuple[NearLink, ...]
    date_flags: tuple[DateFlag, ...]
    dead_letters: tuple[DeadLetterCount, ...]
    tie_flags: tuple[TieFlag, ...] = ()


def _label(row: ManifestRow) -> str:
    return f"{row.source_system}:{row.source_uri}"


def _walk(value: object, path: str = "") -> Iterator[tuple[str, str]]:
    """Every string in a JSON-like value, with its path, such as rows[2].order_date."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key in sorted(value):
            yield from _walk(value[key], f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, f"{path}[{index}]")


def payload_text(payload: object) -> str:
    """The text the near-duplicate check compares: every string in the payload, in key order."""
    return "\n".join(text for _, text in _walk(payload))


def _as_date(text: str) -> date | None:
    match = _DATE.fullmatch(text.strip())
    if match is None:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None


def date_flags(
    payload: object, location: str, loaded_on: date | None = None
) -> tuple[DateFlag, ...]:
    """Dates before 2018, and dates after the load day, in a payload (DESIGN §4, DQ1).

    Each is flagged and kept exactly as written. A future date is only known when the load day is.
    """
    flags: list[DateFlag] = []
    for path, text in _walk(payload):
        found = _as_date(text)
        if found is None:
            continue
        if found < CUTOFF:
            quality = PRE_2018
        elif loaded_on is not None and found > loaded_on:
            quality = FUTURE
        else:
            continue
        flags.append(DateFlag(location=location, path=path, value=text.strip(), ts_quality=quality))
    return tuple(flags)


def _items(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _xes_members(payload: Mapping[object, object]) -> dict[tuple[str, str], set[int]]:
    """Event indices per (case, timestamp), for a XES payload."""
    members: dict[tuple[str, str], set[int]] = {}
    index = 0
    for trace in _items(payload.get("traces")):
        if not isinstance(trace, Mapping):
            continue
        case = trace.get("case_id")
        for event in _items(trace.get("events")):
            index += 1
            stamp = event.get("timestamp") if isinstance(event, Mapping) else None
            if isinstance(case, str) and isinstance(stamp, str):
                members.setdefault((f"case {case}", stamp), set()).add(index)
    return members


def _ocel_members(payload: Mapping[object, object]) -> dict[tuple[str, str], set[int]]:
    """Event indices per (object, time), for an OCEL payload. An event counts once per object."""
    members: dict[tuple[str, str], set[int]] = {}
    for index, event in enumerate(_items(payload.get("events"))):
        if not isinstance(event, Mapping):
            continue
        stamp = event.get("time")
        if not isinstance(stamp, str):
            continue
        for relation in _items(event.get("relationships")):
            if isinstance(relation, Mapping) and isinstance(relation.get("objectId"), str):
                key = (f"object {relation['objectId']}", stamp)
                members.setdefault(key, set()).add(index)
    return members


def tie_flags(payload: object, location: str) -> tuple[TieFlag, ...]:
    """Groups of two or more events that share a timestamp. Flagged, never reordered."""
    if not isinstance(payload, Mapping):
        return ()
    if payload.get("format") == "XES":
        members = _xes_members(payload)
    elif payload.get("format") == "OCEL":
        members = _ocel_members(payload)
    else:
        return ()
    return tuple(
        TieFlag(location=location, group=group, timestamp=stamp, count=len(events))
        for (group, stamp), events in sorted(members.items())
        if len(events) > 1
    )


def _source_counts(manifests: Sequence[ManifestRow]) -> tuple[SourceCount, ...]:
    grouped: dict[str, list[ManifestRow]] = {}
    for row in manifests:
        grouped.setdefault(row.source_system, []).append(row)
    return tuple(
        SourceCount(
            source_system=source,
            versions=len(rows),
            locations=len({row.source_uri for row in rows}),
            contents=len({row.content_hash for row in rows}),
            without_acl=sum(1 for row in rows if row.acl_count == 0),
        )
        for source, rows in sorted(grouped.items())
    )


def _exact_groups(manifests: Sequence[ManifestRow]) -> tuple[ExactGroup, ...]:
    locations: dict[str, set[str]] = {}
    for row in manifests:
        locations.setdefault(row.content_hash, set()).add(_label(row))
    return tuple(
        ExactGroup(content_hash=digest, locations=tuple(sorted(labels)))
        for digest, labels in sorted(locations.items())
        if len(labels) > 1
    )


def build_report(data: DqInput) -> DqReport:
    manifests = sorted(data.manifests, key=lambda row: row.manifest_id)
    with_payload = {str(row.manifest_id): row for row in manifests if row.payload is not None}
    texts = {key: payload_text(row.payload) for key, row in with_payload.items()}
    near: list[NearLink] = []
    for left_key, right_key in near_duplicate_links(texts):
        left, right = with_payload[left_key], with_payload[right_key]
        # Identical content is already an exact group; it is not reported a second time here.
        if left.content_hash != right.content_hash:
            near.append(NearLink(left=_label(left), right=_label(right)))
    flags = tuple(
        flag for row in manifests for flag in date_flags(row.payload, _label(row), row.loaded_on)
    )
    ties = tuple(flag for row in manifests for flag in tie_flags(row.payload, _label(row)))
    return DqReport(
        sources=_source_counts(manifests),
        exact_groups=_exact_groups(manifests),
        near_links=tuple(near),
        date_flags=flags,
        dead_letters=tuple(sorted(data.dead_letters, key=lambda letter: letter.connector)),
        tie_flags=ties,
    )


def headline(report: DqReport) -> list[str]:
    versions = sum(source.versions for source in report.sources)
    dead = sum(letter.count for letter in report.dead_letters)
    return [
        f"Versions: {versions} across {len(report.sources)} sources",
        f"Exact duplicate groups: {len(report.exact_groups)}",
        f"Near-duplicate links: {len(report.near_links)}",
        f"Dates before 2018 or after load flagged (ts_quality = {PRE_2018} or {FUTURE}): "
        f"{len(report.date_flags)}",
        f"Tied timestamp groups: {len(report.tie_flags)}",
        f"Dead letters: {dead}",
    ]


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]], empty: str) -> str:
    if not rows:
        return f"<p class='none'>{html.escape(empty)}</p>"
    head = "".join(f"<th>{html.escape(name)}</th>" for name in headers)
    lines = ["<table>", f"<thead><tr>{head}</tr></thead>", "<tbody>"]
    for row in rows:
        cells = "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row)
        lines.append(f"<tr>{cells}</tr>")
    lines += ["</tbody>", "</table>"]
    return "\n".join(lines)


def render_html(report: DqReport, generated: str) -> str:
    sources = _table(
        ["Source", "Versions", "Locations", "Distinct contents", "Versions without ACL"],
        [
            [s.source_system, s.versions, s.locations, s.contents, s.without_acl]
            for s in report.sources
        ],
        "No versions stored yet. Run make ingest-demo first.",
    )
    groups = _table(
        ["Content (first 12 hex digits)", "Locations"],
        [[g.content_hash[:12], ", ".join(g.locations)] for g in report.exact_groups],
        "No exact duplicates.",
    )
    links = _table(
        ["Left", "Right"],
        [[link.left, link.right] for link in report.near_links],
        "No near-duplicate links. A pair whose numbers or dates differ is never linked.",
    )
    flags = _table(
        ["Location", "Path", "Value", "ts_quality"],
        [[f.location, f.path, f.value, f.ts_quality] for f in report.date_flags],
        "No dates before 2018 or after the load.",
    )
    ties = _table(
        ["Location", "Case or object", "Timestamp", "Events"],
        [[t.location, t.group, t.timestamp, t.count] for t in report.tie_flags],
        "No tied timestamps.",
    )
    dead = _table(
        ["Connector", "Dead letters"],
        [[d.connector, d.count] for d in report.dead_letters],
        "No dead letters.",
    )
    not_checked = "".join(f"<li>{html.escape(item)}</li>" for item in NOT_CHECKED)
    parts = [
        "<!DOCTYPE html>",
        "<html lang='en'>",
        "<head>",
        "<meta charset='utf-8'>",
        "<title>Data-quality report</title>",
        f"<style>{_CSS}</style>",
        "</head>",
        "<body>",
        "<h1>Data-quality report</h1>",
        f"<p class='meta'>Generated {html.escape(generated)}. "
        "Flags and links only: no value is changed.</p>",
        "<ul>",
        *(f"<li>{html.escape(line)}</li>" for line in headline(report)),
        "</ul>",
        "<h2>Counts by source</h2>",
        sources,
        "<h2>Exact duplicates</h2>",
        groups,
        "<h2>Near-duplicate links</h2>",
        links,
        "<h2>Dates before 2018 or after the load</h2>",
        flags,
        "<h2>Tied timestamps</h2>",
        ties,
        "<h2>Dead letters</h2>",
        dead,
        "<h2>Not checked in this build</h2>",
        f"<ul>{not_checked}</ul>",
        "</body>",
        "</html>",
    ]
    return "\n".join(parts) + "\n"


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"expected an integer from the database, got {type(value).__name__}")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected text from the database, got {type(value).__name__}")
    return value


def load_input(db: SqlExecutor) -> DqInput:
    """Read the versions, their ACL counts and the dead letters. Reads only."""
    manifests = tuple(
        ManifestRow(
            manifest_id=_int(row[0]),
            source_system=_text(row[1]),
            source_uri=_text(row[2]),
            content_hash=_text(row[3]),
            payload=row[4] if isinstance(row[4], Mapping) else None,
            acl_count=_int(row[5]),
            loaded_on=row[6].date() if isinstance(row[6], datetime) else None,
        )
        for row in db.execute(_MANIFESTS_SQL, ())
    )
    dead = tuple(
        DeadLetterCount(connector=_text(row[0]), count=_int(row[1]))
        for row in db.execute(_DEAD_LETTERS_SQL, ())
    )
    return DqInput(manifests=manifests, dead_letters=dead)
