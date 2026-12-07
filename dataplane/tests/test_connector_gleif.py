"""GLEIF connector tests (Phase 1, task 1.5): fixture-backed, plus negative cases."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.gleif import GleifConnector, lei_is_valid

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "gleif"
ACL = ("group:master-data",)
INGESTED = datetime(2026, 12, 7, tzinfo=UTC)
GOOD_ONE = "TEACH000000000000152"
GOOD_TWO = "TEACH000000000000249"


def _connector(root: Path) -> GleifConnector:
    return GleifConnector(root, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "gleif"
    shutil.copytree(FIXTURES, root)
    return root


def test_a_valid_extract_keeps_every_record_and_its_teaching_tag(tmp_path: Path) -> None:
    items = list(_connector(_copy(tmp_path)).read_incremental(None))
    assert len(items) == 1
    result = items[0]
    assert isinstance(result, ReadResult)
    envelope = result.envelope
    assert envelope.mime_type == "text/csv"
    assert envelope.acl_principals == ACL
    assert envelope.payload is not None
    assert envelope.payload["format"] == "GLEIF-LEI"
    assert envelope.payload["records"] == [
        {
            "LEI": GOOD_ONE,
            "legal_name": "Synthetic Supplier One Ltd",
            "country": "GB",
            "status": "ACTIVE",
            "tag": "assigned_for_teaching",
        },
        {
            "LEI": GOOD_TWO,
            "legal_name": "Synthetic Supplier Two GmbH",
            "country": "DE",
            "status": "ACTIVE",
            "tag": "assigned_for_teaching",
        },
    ]


def test_an_lei_with_a_wrong_check_digit_dead_letters_the_file_with_its_line(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    path = root / "lei_extract.csv"
    path.write_text(
        path.read_text(encoding="utf-8").replace(GOOD_ONE, "TEACH000000000000153"),
        encoding="utf-8",
    )
    items = list(_connector(root).read_incremental(None))
    assert len(items) == 1
    error = items[0]
    assert isinstance(error, RecordError)
    assert "line 2: invalid LEI" in error.error


def test_an_extract_without_an_lei_column_is_dead_lettered(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "lei_extract.csv").write_text("name,country\nAcme,GB\n", encoding="utf-8")
    error = next(iter(_connector(root).read_incremental(None)))
    assert isinstance(error, RecordError)
    assert "no LEI column" in error.error


@pytest.mark.parametrize(
    ("lei", "valid"),
    [
        (GOOD_ONE, True),
        (GOOD_TWO, True),
        ("teach000000000000152", False),  # lower case is not an ISO 17442 LEI
        ("TEACH00000000000152", False),  # 19 characters
        ("TEACH000000000000153", False),  # wrong check digits
    ],
)
def test_lei_check_accepts_only_well_formed_leis_with_valid_check_digits(
    lei: str, valid: bool
) -> None:
    assert lei_is_valid(lei) is valid


def test_discover_lists_the_csv_extract(tmp_path: Path) -> None:
    assert list(_connector(_copy(tmp_path)).discover()) == ["lei_extract.csv"]


def test_an_empty_acl_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="acl_principals"):
        GleifConnector(FIXTURES, acl_principals=(), load_id="load-1", ingested_at=INGESTED)
