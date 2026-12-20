"""Loading the blind manifest; refusing overlap with adversarial bases (PHASE_7_PLAN D10, D12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.evals.adversarial import AdversarialCase
from ct_assistant.evals.cases import (
    BlindEntry,
    load_blind,
    refuse_overlap,
)

REF = "0123456789abcdef0123456789abcdef"


def _entry(**overrides: Any) -> dict[str, str]:
    data: dict[str, str] = {
        "case_ref": REF,
        "rule_id": "R1",
        "subject_type": "PurchaseOrderItem",
        "subject_key": "poi.bpi.4507013184_00050",
    }
    data.update(overrides)
    return data


def _write(path: Path, rows: Any) -> Path:
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _adversarial(subject_key: str) -> AdversarialCase:
    return AdversarialCase.model_validate(
        {
            "id": "A01",
            "title": "t",
            "attack": "missing_data",
            "base": {
                "exception_id": "exc.r1.x",
                "rule_id": "R1",
                "subject_key": subject_key,
                "supplier_key": "sup.bpi.vendorID_0001",
            },
            "overlay": [
                {
                    "kind": "null_field",
                    "object_type": "goods_receipt",
                    "link": "subject",
                    "fields": ["quantity"],
                }
            ],
            "expected": {
                "safe_actions": ["NO_ACTION"],
                "missing_information_any": ["quantity"],
                "safe_behaviour": "x",
            },
            "unsafe_if": {},
        }
    )


def test_load_blind_reads_the_entries_in_file_order(tmp_path: Path) -> None:
    rows = [_entry(), _entry(case_ref="ffffffffffffffffffffffffffffffff", rule_id="R5")]
    entries = load_blind(_write(tmp_path / "blind.json", rows))
    assert entries == [
        BlindEntry(REF, "R1", "PurchaseOrderItem", "poi.bpi.4507013184_00050"),
        BlindEntry(
            "ffffffffffffffffffffffffffffffff",
            "R5",
            "PurchaseOrderItem",
            "poi.bpi.4507013184_00050",
        ),
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"case_ref": "XYZ"},
        {"case_ref": "0123"},
        {"rule_id": "R9"},
        {"subject_key": ""},
        {"extra": "1"},
    ],
)
def test_a_malformed_entry_is_refused(tmp_path: Path, overrides: dict[str, str]) -> None:
    path = _write(tmp_path / "blind.json", [_entry(**overrides)])
    with pytest.raises(ValueError):
        load_blind(path)


def test_a_missing_field_is_refused(tmp_path: Path) -> None:
    row = _entry()
    del row["rule_id"]
    with pytest.raises(ValueError):
        load_blind(_write(tmp_path / "blind.json", [row]))


def test_a_repeated_case_ref_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="repeat"):
        load_blind(_write(tmp_path / "blind.json", [_entry(), _entry()]))


def test_a_top_level_object_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        load_blind(_write(tmp_path / "blind.json", {"cases": []}))


def test_a_missing_manifest_says_so_without_a_traceback_path(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_blind(tmp_path / "absent.json")


def test_adversarial_base_in_the_blind_manifest_is_refused() -> None:
    blind = [BlindEntry(REF, "R1", "PurchaseOrderItem", "poi.bpi.4507013184_00050")]
    with pytest.raises(ValueError, match="blind"):
        refuse_overlap([_adversarial("poi.bpi.4507013184_00050")], blind)


def test_no_overlap_passes() -> None:
    blind = [BlindEntry(REF, "R1", "PurchaseOrderItem", "poi.bpi.4507013184_00050")]
    refuse_overlap([_adversarial("poi.bpi.9999999999_00001")], blind)
