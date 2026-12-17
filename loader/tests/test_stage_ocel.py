"""Unit tests for the streaming OCEL stager (Phase 3, task 3.6) on fixtures/bpi_mini.jsonocel.

Parsing, ids, typing, hashing, the zip check and the CLI refusal only: nothing here opens a database
connection. The staging into stg.ocel_object, stg.ocel_event and stg.ocel_e2o is exercised by the
real run (make target stage_ocel) and by the second run that must change 0 rows.

Fixture facts (mirrors bpi_mini.xes): 11 events in 3 cases (4500000001_00010: 5 events,
4500000001_00020: 2, 4500000002_00010: 4). Objects: 2 PO, 3 POItem, 2 Vendor, 5 Resource.
Event 1900007 has no Resource object (org:resource NONE); event 1900008 has eCumNetWorth "n/a".
"""

from __future__ import annotations

import inspect
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_loader import stage_ocel
from ct_loader.stage_ocel import StageError, iter_events, iter_objects, verify_extracted

FIXTURE = Path(__file__).parent / "fixtures" / "bpi_mini.jsonocel"


@pytest.fixture
def events() -> list[stage_ocel.EventRow]:
    return list(iter_events(FIXTURE))


@pytest.fixture
def objects() -> dict[str, stage_ocel.ObjectRow]:
    return {row.object_id: row for row in iter_objects(FIXTURE)}


def _write_ocel(path: Path, events_body: str, objects_body: str = "{}") -> Path:
    document = (
        '{"ocel:global-event": {}, "ocel:global-object": {}, "ocel:global-log": {},'
        f'"ocel:events": {{{events_body}}}, "ocel:objects": {objects_body}}}'
    )
    path.write_text(document, encoding="utf-8")
    return path


def _event_json(
    timestamp: str = "2018-06-01T08:00:00",
    activity: str = "Create Purchase Order Item",
    omap: str = '["2000001"]',
) -> str:
    return (
        f'"ocel:timestamp": "{timestamp}", "ocel:activity": "{activity}", '
        f'"ocel:vmap": {{"cID": "4500000001_00010"}}, "ocel:omap": {omap}'
    )


def test_iter_objects_types_and_counts(objects: dict[str, stage_ocel.ObjectRow]) -> None:
    assert len(objects) == 12
    types = [row.object_type for row in objects.values()]
    assert types.count("PO") == 2
    assert types.count("POItem") == 3
    assert types.count("Vendor") == 2
    assert types.count("Resource") == 5


def test_object_attrs_are_the_ovmap(objects: dict[str, stage_ocel.ObjectRow]) -> None:
    assert objects["3000001"].attrs == {}
    assert objects["3000001"].object_type == "POItem"


def test_iter_events_keeps_file_order_and_count(events: list[stage_ocel.EventRow]) -> None:
    assert len(events) == 11
    assert [e.event_id for e in events] == [f"{n}" for n in range(1900001, 1900012)]


def test_iter_events_is_lazy() -> None:
    assert inspect.isgenerator(iter_events(FIXTURE))


def test_event_type_is_the_activity(events: list[stage_ocel.EventRow]) -> None:
    assert events[0].event_type == "Create Purchase Order Item"
    assert events[3].event_type == "Clear Invoice"


def test_naive_timestamp_is_utc(events: list[stage_ocel.EventRow]) -> None:
    assert events[0].ts_raw == "2018-06-01T08:00:00"
    assert events[0].occurred_at == datetime(2018, 6, 1, 8, 0, tzinfo=UTC)
    assert events[0].occurred_at.tzinfo is UTC


def test_1948_timestamp_kept_and_parsed(events: list[stage_ocel.EventRow]) -> None:
    dated_1948 = events[4]
    assert dated_1948.ts_raw == "1948-01-26T22:59:00"
    assert dated_1948.occurred_at == datetime(1948, 1, 26, 22, 59, tzinfo=UTC)


def test_attrs_are_the_vmap_as_written(events: list[stage_ocel.EventRow]) -> None:
    attrs: dict[str, Any] = events[0].attrs
    assert attrs["cID"] == "4500000001_00010"
    assert attrs["cPOID"] == 4500000001.0
    assert isinstance(attrs["eCumNetWorth"], float)
    assert attrs["resource"] == "USER_01"


def test_non_numeric_net_worth_is_kept_as_text(events: list[stage_ocel.EventRow]) -> None:
    assert events[7].attrs["eCumNetWorth"] == "n/a"


def test_objects_follow_omap_order(events: list[stage_ocel.EventRow]) -> None:
    assert events[0].objects == ("2000001", "3000001", "4000001", "5000001")


def test_event_without_resource_has_three_objects(events: list[stage_ocel.EventRow]) -> None:
    assert events[6].objects == ("2000001", "3000002", "4000001")


def test_every_event_object_is_in_the_objects_section(
    events: list[stage_ocel.EventRow], objects: dict[str, stage_ocel.ObjectRow]
) -> None:
    referenced = {oid for event in events for oid in event.objects}
    assert referenced <= set(objects)


def test_duplicate_object_in_omap_raises(tmp_path: Path) -> None:
    path = _write_ocel(tmp_path / "dup.jsonocel", '"1": {' + _event_json(omap='["2", "2"]') + "}")
    with pytest.raises(StageError, match="1"):
        list(iter_events(path))


def test_missing_activity_names_the_event(tmp_path: Path) -> None:
    body = '"77": {"ocel:timestamp": "2018-06-01T08:00:00", "ocel:vmap": {}, "ocel:omap": []}'
    with pytest.raises(StageError, match="77"):
        list(iter_events(_write_ocel(tmp_path / "noact.jsonocel", body)))


def test_unparsable_timestamp_names_the_event(tmp_path: Path) -> None:
    body = '"88": {' + _event_json(timestamp="01/06/2018") + "}"
    with pytest.raises(StageError, match="88"):
        list(iter_events(_write_ocel(tmp_path / "badts.jsonocel", body)))


def test_event_row_hash_is_stable_and_sensitive(events: list[stage_ocel.EventRow]) -> None:
    first = stage_ocel.row_hash(stage_ocel.event_values(events[0]))
    again = stage_ocel.row_hash(stage_ocel.event_values(events[0]))
    other = stage_ocel.row_hash(stage_ocel.event_values(events[1]))
    assert first == again
    assert first != other
    assert len(first) == 64


def test_row_hash_ignores_bookkeeping(events: list[stage_ocel.EventRow]) -> None:
    values = stage_ocel.event_values(events[0])
    with_bookkeeping = {**values, "_load_id": "x", "_loaded_at": "y", "_row_hash": "z"}
    assert stage_ocel.row_hash(values) == stage_ocel.row_hash(with_bookkeeping)


def test_stage_rejects_a_non_positive_batch_size_before_connecting() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        stage_ocel.stage(
            None,  # type: ignore[arg-type]  # never used: the check runs first
            FIXTURE,
            load_id="stage_ocel-test",
            loaded_at=datetime(2026, 12, 13, tzinfo=UTC),
            batch_size=0,
        )


def _zip_with(path: Path, member: str, source: Path) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, arcname=member)
    return path


def test_verify_extracted_accepts_the_zip_member(tmp_path: Path) -> None:
    archive = _zip_with(tmp_path / "BPIC19.zip", "BPIC19.jsonocel", FIXTURE)
    verify_extracted(archive, FIXTURE, member="BPIC19.jsonocel")


def test_verify_extracted_rejects_a_changed_file(tmp_path: Path) -> None:
    archive = _zip_with(tmp_path / "BPIC19.zip", "BPIC19.jsonocel", FIXTURE)
    changed = tmp_path / "changed.jsonocel"
    changed.write_bytes(FIXTURE.read_bytes().replace(b"companyID_0000", b"companyID_0009", 1))
    with pytest.raises(StageError, match="differs"):
        verify_extracted(archive, changed, member="BPIC19.jsonocel")


def test_verify_extracted_rejects_a_missing_member(tmp_path: Path) -> None:
    archive = _zip_with(tmp_path / "BPIC19.zip", "other.txt", FIXTURE)
    with pytest.raises(StageError, match="not in"):
        verify_extracted(archive, FIXTURE, member="BPIC19.jsonocel")


def test_main_refuses_a_path_outside_data_raw(capsys: pytest.CaptureFixture[str]) -> None:
    assert stage_ocel.main(["--file", str(FIXTURE)]) == 1
    assert "not under" in capsys.readouterr().err


def test_fixture_is_valid_json() -> None:
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert len(document["ocel:events"]) == 11
    assert len(document["ocel:objects"]) == 12
