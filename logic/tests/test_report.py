"""The logic report (PHASE_4_PLAN sections 5.2 and 9.1 G4.10, task 4.20 wiring).

summarise() is pure: the counts in, the report out. collect() (the SQL) is in the live tests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_logic import report
from ct_logic.paths import LOGIC_ROOT
from ct_logic.types import END_OF_TIME, RULE_IDS


def _inputs() -> report.ReportInputs:
    return report.ReportInputs(
        as_of_label="end",
        items={"bpi": 1000, "sim": 500},
        fires={("R1", "bpi"): 3, ("R1", "sim"): 1, ("DQ1", "bpi"): 10},
        po_groups=7,
        conformance={"D2": 3, "D6": 1},
        open_exceptions=12,
        synthetic_exceptions=3,
    )


def test_summarise_rates_per_1000_items_per_rule_and_source() -> None:
    out = report.summarise(_inputs(), analysts=5, inbox_target_per_analyst=200)
    rates = out["fires_per_1000_items"]
    assert set(rates) == set(RULE_IDS)
    assert rates["R1"] == {"bpi": "3.00", "sim": "2.00"}
    assert rates["DQ1"] == {"bpi": "10.00", "sim": "0.00"}
    assert rates["R8"] == {"bpi": "0.00", "sim": "0.00"}


def test_summarise_inbox_and_conformance_and_synthetic_share() -> None:
    out = report.summarise(_inputs(), analysts=5, inbox_target_per_analyst=200)
    assert out["open_po_groups"] == 7
    assert out["open_po_groups_per_analyst"] == "1.40"
    assert out["over_inbox_target"] is False
    assert out["conformance_violations"] == {
        "D1": 0,
        "D2": 3,
        "D3": 0,
        "D4": 0,
        "D5": 0,
        "D6": 1,
        "D7": 0,
    }
    assert out["relies_on_synthetic_share"] == "0.2500"
    assert out["exceptions_open"] == 12
    assert out["as_of"] == "end"


def test_summarise_flags_an_inbox_over_target() -> None:
    out = report.summarise(_inputs(), analysts=2, inbox_target_per_analyst=3)
    assert out["open_po_groups_per_analyst"] == "3.50"
    assert out["over_inbox_target"] is True


def test_summarise_leaves_rates_and_shares_empty_when_nothing_to_divide() -> None:
    empty = report.ReportInputs(
        as_of_label="end",
        items={"bpi": 0},
        fires={},
        po_groups=0,
        conformance={},
        open_exceptions=0,
        synthetic_exceptions=0,
    )
    out = report.summarise(empty, analysts=5, inbox_target_per_analyst=200)
    assert out["fires_per_1000_items"]["R1"] == {"bpi": None}
    assert out["relies_on_synthetic_share"] is None


def test_as_of_label_is_end_or_a_compact_utc_stamp() -> None:
    assert report.as_of_label(END_OF_TIME) == "end"
    assert report.as_of_label(datetime(2018, 2, 15, tzinfo=UTC)) == "20180215T000000Z"


class _Conn:
    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def test_main_writes_the_report_file_with_sorted_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report, "connect_logic", lambda: _Conn())
    monkeypatch.setattr(report, "_clock_as_of", lambda conn: datetime(2018, 2, 15, tzinfo=UTC))
    monkeypatch.setattr(report, "collect", lambda conn, label: _inputs())
    out = tmp_path / "report.json"
    assert report.main(["--out", str(out)]) == 0
    payload: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    assert payload["as_of"] == "end"
    assert list(payload) == sorted(payload)


def test_main_default_path_is_under_the_logic_work_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(report, "WORK_DIR", tmp_path)
    monkeypatch.setattr(report, "connect_logic", lambda: _Conn())
    monkeypatch.setattr(report, "_clock_as_of", lambda conn: datetime(2018, 2, 15, tzinfo=UTC))
    monkeypatch.setattr(report, "collect", lambda conn, label: _inputs())
    assert report.main([]) == 0
    assert (tmp_path / "report-20180215T000000Z.json").is_file()


def test_main_refuses_an_absent_clock_with_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def absent(conn: object) -> datetime:
        raise RuntimeError("ops.clock has no row")

    monkeypatch.setattr(report, "connect_logic", lambda: _Conn())
    monkeypatch.setattr(report, "_clock_as_of", absent)
    assert report.main(["--out", "unused.json"]) == 2
    assert "ops.clock" in capsys.readouterr().err


def test_default_work_folder_is_the_logic_output_folder() -> None:
    assert LOGIC_ROOT.parent / "data" / "work" / "logic" == report.WORK_DIR
