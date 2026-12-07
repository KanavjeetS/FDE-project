"""XES and OCEL connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.xes_ocel import XesOcelConnector

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "xes_ocel"
ACL = ("group:process-mining",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)


def _connector(root: Path) -> XesOcelConnector:
    return XesOcelConnector(root, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "xes_ocel"
    shutil.copytree(FIXTURES, root)
    return root


def _by_uri(root: Path) -> dict[str, ReadResult | RecordError]:
    keyed: dict[str, ReadResult | RecordError] = {}
    for item in _connector(root).read_incremental(None):
        uri = item.envelope.source_uri if isinstance(item, ReadResult) else item.source_uri
        keyed[uri] = item
    return keyed


def test_an_xes_log_becomes_its_traces_and_events(tmp_path: Path) -> None:
    xes = _by_uri(_copy(tmp_path))["sample.xes"]
    assert isinstance(xes, ReadResult)
    assert xes.envelope.mime_type == "application/xml"
    assert xes.envelope.acl_principals == ACL
    assert xes.envelope.payload is not None
    assert xes.envelope.payload["format"] == "XES"
    assert xes.envelope.payload["traces"] == [
        {
            "case_id": "PO-1001",
            "attributes": {"concept:name": "PO-1001"},
            "events": [
                {
                    "activity": "Create Purchase Order",
                    "timestamp": "2026-11-02T09:00:00.000+00:00",
                    "attributes": {
                        "concept:name": "Create Purchase Order",
                        "time:timestamp": "2026-11-02T09:00:00.000+00:00",
                    },
                },
                {
                    "activity": "Receive Goods",
                    "timestamp": "2026-11-09T14:30:00.000+00:00",
                    "attributes": {
                        "concept:name": "Receive Goods",
                        "time:timestamp": "2026-11-09T14:30:00.000+00:00",
                    },
                },
                {
                    "activity": "Confirm Receipt",
                    "timestamp": "2026-11-09T14:30:00.000+00:00",
                    "attributes": {
                        "concept:name": "Confirm Receipt",
                        "time:timestamp": "2026-11-09T14:30:00.000+00:00",
                    },
                },
            ],
        }
    ]


def test_an_ocel_log_keeps_its_objects_and_events(tmp_path: Path) -> None:
    ocel = _by_uri(_copy(tmp_path))["sample.jsonocel"]
    assert isinstance(ocel, ReadResult)
    assert ocel.envelope.mime_type == "application/json"
    assert ocel.envelope.payload is not None
    assert ocel.envelope.payload["format"] == "OCEL"
    events = ocel.envelope.payload["events"]
    assert isinstance(events, list)
    assert events[0]["type"] == "Create Purchase Order"


def test_malformed_xml_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "broken.xes").write_text("<log><trace>", encoding="utf-8")
    assert isinstance(_by_uri(root)["broken.xes"], RecordError)


def test_a_trace_without_a_case_id_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "nocase.xes").write_text(
        '<log xmlns="http://www.xes-standard.org/"><trace></trace></log>', encoding="utf-8"
    )
    error = _by_uri(root)["nocase.xes"]
    assert isinstance(error, RecordError)
    assert "concept:name" in error.error


def test_a_document_that_is_not_a_xes_log_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "other.xes").write_text("<report/>", encoding="utf-8")
    error = _by_uri(root)["other.xes"]
    assert isinstance(error, RecordError)
    assert "not a XES log" in error.error


def test_an_ocel_event_without_a_time_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "notime.jsonocel").write_text(
        '{"objects": [], "events": [{"id": "e9", "type": "Pay"}]}', encoding="utf-8"
    )
    error = _by_uri(root)["notime.jsonocel"]
    assert isinstance(error, RecordError)
    assert "lacks time or type" in error.error


def test_an_ocel_document_that_is_not_an_object_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "list.jsonocel").write_text("[]", encoding="utf-8")
    error = _by_uri(root)["list.jsonocel"]
    assert isinstance(error, RecordError)
    assert "not an OCEL 2.0 document" in error.error


def test_only_log_files_are_discovered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "notes.txt").write_text("not a log", encoding="utf-8")
    assert sorted(_connector(root).discover()) == ["sample.jsonocel", "sample.xes"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        XesOcelConnector(FIXTURES, acl_principals=(), load_id="load-1", ingested_at=INGESTED)
