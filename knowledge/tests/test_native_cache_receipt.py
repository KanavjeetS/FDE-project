"""Receipt checks protect hosted native proof; fake samples here never constitute measurements."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from check_native_cache_receipt import main


@pytest.mark.parametrize("status", ["skipped", "failure", "error"])
def test_an_unexecuted_or_failed_native_case_is_not_proof(tmp_path: Path, status: str) -> None:
    report = tmp_path / "fake.xml"
    report.write_text(
        '<testsuite><testcase name="test_mixed_scope_exact_lookup_latency">'
        f"<{status}/></testcase></testsuite>"
    )
    with pytest.raises(ValueError, match="invalid native proof"):
        main(["junit", str(report), "1"])


def test_wrong_native_test_name_cannot_satisfy_the_gate(tmp_path: Path) -> None:
    report = tmp_path / "fake.xml"
    report.write_text('<testsuite><testcase name="other"/></testsuite>')
    with pytest.raises(ValueError, match="invalid native proof"):
        main(["junit", str(report), "1"])


def test_missing_timing_receipt_is_not_proof(tmp_path: Path) -> None:
    log = tmp_path / "fake.log"
    log.write_text("1 skipped")
    with pytest.raises(ValueError, match="missing or ambiguous"):
        main(["timings", str(log), "candidate"])


def test_truncated_samples_cannot_emit_a_latency_summary(tmp_path: Path) -> None:
    log = tmp_path / "fake.log"
    log.write_text(
        json.dumps(
            {
                "engine": "synthetic-receipt-unit-test",
                "seed": 23841,
                "unit": "ns",
                "rounds": [{"hit": [1], "miss": [1]}] * 3,
            }
        )
    )
    with pytest.raises(ValueError, match="incomplete hit"):
        main(["timings", str(log), "candidate"])
