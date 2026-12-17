"""Unit tests of the bridge slice (Phase 3, task 3.16; spec section 6.1 and 6.4).

The reader's statements are checked with a recording connection; the live effect is in
tests/smoke/test_remove_fixture_live.py and the RUNBOOK gate (3.22).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from ct_dataplane.bridge.mapping import BRIDGED_OBJECT_TABLES
from ct_dataplane.bridge.reader import OntReader
from ct_dataplane.bridge.slice import SLICE_WHERE, Slice, SliceError, load_slice, within_slice

PO_A = "po.bpi.companyID_0000.4507002031"
PO_B = "po.bpi.companyID_0000.4507006994"
PLACEHOLDER: re.Pattern[str] = re.compile(r"%\([A-Za-z_]+\)s|%s|%")


def _write_sample(tmp_path: Path, keys: Sequence[str]) -> tuple[Path, Path]:
    path = tmp_path / "sample.jsonl"
    path.write_text("".join(json.dumps({"po": key}) + "\n" for key in keys), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    sha_path = tmp_path / "sample.sha256"
    sha_path.write_text(f"{digest}  sample.jsonl\n", encoding="utf-8")
    return path, sha_path


class _Cursor:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> None:
        self._conn.queries.append((query.as_string(None), params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return []

    def fetchone(self) -> None:
        return None


class _Conn:
    """Records each statement's SQL text and parameters; returns no rows."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, Any]] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self)


@pytest.fixture
def recording() -> _Conn:
    return _Conn()


# -- load_slice -------------------------------------------------------------------------------


def test_load_slice_reads_the_po_keys_sorted(tmp_path: Path) -> None:
    path, sha_path = _write_sample(tmp_path, [PO_B, PO_A])
    assert load_slice(path, sha_path) == Slice(po_keys=(PO_A, PO_B))


def test_a_changed_sample_is_refused(tmp_path: Path) -> None:
    path, sha_path = _write_sample(tmp_path, [PO_A])
    path.write_text(json.dumps({"po": PO_B}) + "\n", encoding="utf-8")
    with pytest.raises(SliceError):
        load_slice(path, sha_path)


def test_an_empty_sample_is_refused(tmp_path: Path) -> None:
    path, sha_path = _write_sample(tmp_path, [])
    with pytest.raises(SliceError):
        load_slice(path, sha_path)


def test_a_missing_sidecar_is_refused(tmp_path: Path) -> None:
    path, sha_path = _write_sample(tmp_path, [PO_A])
    sha_path.unlink()
    with pytest.raises(SliceError):
        load_slice(path, sha_path)


# -- the predicates ---------------------------------------------------------------------------


def test_one_predicate_per_bridged_table() -> None:
    assert set(SLICE_WHERE) == set(BRIDGED_OBJECT_TABLES)


@pytest.mark.parametrize("table", BRIDGED_OBJECT_TABLES)
def test_each_predicate_binds_only_the_po_list(table: str) -> None:
    predicate = SLICE_WHERE[table]
    assert set(PLACEHOLDER.findall(predicate)) <= {"%(po)s"}
    assert "{" not in predicate and "}" not in predicate


@pytest.mark.parametrize("table", ["organization", "legal_entity", "supplier", "employee", "email"])
def test_the_reference_tables_are_all_in_the_slice(table: str) -> None:
    assert SLICE_WHERE[table].strip() == "true"


# -- the reader -------------------------------------------------------------------------------


@pytest.mark.parametrize("table", BRIDGED_OBJECT_TABLES)
def test_reader_statement_per_table_carries_its_predicate_and_the_fixture_guard(
    recording: _Conn, table: str
) -> None:
    reader = OntReader(recording, page_size=5, slice=Slice(po_keys=(PO_A, PO_B)))  # type: ignore[arg-type]
    list(reader.objects(table))
    text, params = recording.queries[0]
    assert SLICE_WHERE[table] in text
    assert "_src_system <> 'fixture'" in text
    assert params == {"po": [PO_A, PO_B], "limit": 5}


def test_the_link_reader_is_restricted_too(recording: _Conn) -> None:
    reader = OntReader(recording, page_size=5, slice=Slice(po_keys=(PO_A,)))  # type: ignore[arg-type]
    list(reader.links("po_item", "material_id"))
    text, params = recording.queries[0]
    assert SLICE_WHERE["po_item"] in text
    assert "material_id" in text
    assert params == {"po": [PO_A], "limit": 5}


def test_the_organization_list_leaves_out_fixture_rows(recording: _Conn) -> None:
    reader = OntReader(recording, page_size=5, slice=Slice(po_keys=(PO_A,)))  # type: ignore[arg-type]
    reader.organizations()
    text, _ = recording.queries[0]
    assert "_src_system <> 'fixture'" in text


def test_a_reader_without_a_slice_adds_no_predicate(recording: _Conn) -> None:
    reader = OntReader(recording, page_size=5)  # type: ignore[arg-type]
    list(reader.objects("purchase_order"))
    text, params = recording.queries[0]
    assert "fixture" not in text
    assert params == {"limit": 5}


# -- links to ids outside the slice -----------------------------------------------------------


def test_a_link_whose_target_is_outside_the_slice_is_dropped_and_counted() -> None:
    pairs = [("poi.a", "mat.1"), ("poi.b", "mat.9")]
    kept, dropped = within_slice(pairs, {"mat.1"})
    assert kept == [("poi.a", "mat.1")]
    assert dropped == 1


def test_no_link_is_dropped_when_every_target_is_in_the_slice() -> None:
    kept, dropped = within_slice([("poi.a", "mat.1")], {"mat.1", "mat.2"})
    assert kept == [("poi.a", "mat.1")]
    assert dropped == 0
