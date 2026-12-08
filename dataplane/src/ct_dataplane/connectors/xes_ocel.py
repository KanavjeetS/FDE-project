"""XES and OCEL event-log connector (Phase 1, task 1.5; docs/CONNECTORS.md).

Each log file version is one envelope. A XES log (.xes) becomes its cases and events; an OCEL 2.0
document (.jsonocel) keeps its objects and events. Timestamps are kept as the source wrote them:
flagging odd dates is the DQ report's job (DESIGN section 4), not the connector's. A log that does
not parse, or that lacks a case id, an activity, a time or a type, is dead-lettered whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import (
    Entry,
    Mark,
    listing,
    mark_parse,
    mark_text,
    read_regular_file,
)
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "xes_ocel"
LOG_SUFFIXES = (".xes", ".jsonocel")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attr(element: ET.Element, key: str) -> str | None:
    for child in element:
        if child.get("key") == key:
            return child.get("value")
    return None


def _attributes(element: ET.Element) -> dict[str, object]:
    """Every attribute of a trace or event, as written: a string, or a list for a list attribute.

    Types (date, int, ...) are kept as text. Typed columns come with stg in Phase 3 (ADR-13).
    """
    found: dict[str, object] = {}
    for child in element:
        key = child.get("key")
        if key is None:
            continue
        value = child.get("value")
        if value is not None:
            found[key] = value
        else:
            found[key] = [
                nested.get("value")
                for nested in child.iter()
                if nested is not child and nested.get("value") is not None
            ]
    return found


def _xes(data: bytes) -> dict[str, object]:
    # The stdlib parser reads local, trusted logs only; defusedxml would be the hardened option.
    root = ET.fromstring(data)  # noqa: S314 - see the import note above
    if _local(root.tag) != "log":
        raise ValueError("root element is not a XES log")
    traces: list[dict[str, object]] = []
    for trace in root:
        if _local(trace.tag) != "trace":
            continue
        case = _attr(trace, "concept:name")
        if not case:
            raise ValueError("trace without a concept:name case id")
        events: list[dict[str, object]] = []
        for event in trace:
            if _local(event.tag) != "event":
                continue
            activity = _attr(event, "concept:name")
            timestamp = _attr(event, "time:timestamp")
            if activity is None or timestamp is None:
                raise ValueError(f"event in case {case} lacks an activity or timestamp")
            events.append(
                {"activity": activity, "timestamp": timestamp, "attributes": _attributes(event)}
            )
        traces.append({"case_id": case, "attributes": _attributes(trace), "events": events})
    return {"format": "XES", "traces": traces}


def _ocel(data: bytes) -> dict[str, object]:
    document = json.loads(data.decode("utf-8"))
    if (
        not isinstance(document, dict)
        or not isinstance(document.get("objects"), list)
        or not isinstance(document.get("events"), list)
    ):
        raise ValueError("not an OCEL 2.0 document: objects and events are required")
    for event in document["events"]:
        if not isinstance(event, dict) or "time" not in event or "type" not in event:
            raise ValueError("an event lacks time or type")
    return {"format": "OCEL", "objects": document["objects"], "events": document["events"]}


def _mime(rel: str) -> str:
    return "application/xml" if rel.endswith(".xes") else "application/json"


class XesOcelConnector:
    name = SOURCE

    def __init__(
        self,
        root: Path,
        *,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._root = root
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def _logs(self) -> list[Entry]:
        return [entry for entry in listing(self._root, "*") if entry[0][1].endswith(LOG_SUFFIXES)]

    def discover(self) -> Iterable[str]:
        return [mark[1] for mark, _, _ in self._logs()]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = mark_parse(cursor)
        for mark, path, problem in self._logs():
            if after is not None and mark <= after:
                continue
            yield self._read_one(mark, path, problem)

    def _read_one(self, mark: Mark, path: Path, problem: str | None) -> Item:
        cursor = mark_text(mark)
        rel = mark[1]
        if problem is not None:
            return RecordError(source_uri=rel, error=problem, cursor=cursor)
        try:
            data = read_regular_file(path)
        except OSError as exc:
            return RecordError(
                source_uri=rel, error=f"could not read file: {type(exc).__name__}", cursor=cursor
            )
        try:
            payload = _xes(data) if rel.endswith(".xes") else _ocel(data)
        except (ValueError, ET.ParseError) as exc:
            return RecordError(source_uri=rel, error=str(exc), cursor=cursor)
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=rel,
            content_hash=sha256_hex(data),
            mime_type=_mime(rel),
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=str(mark[0]),
            modified_at=datetime.fromtimestamp(mark[0] / 1_000_000_000, tz=UTC),
            acl_principals=self._acl,
            payload=payload,
        )
        return ReadResult(envelope=envelope, cursor=cursor)
