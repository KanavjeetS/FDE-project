"""The pm4py conformance lab (Phase 4, task 4.16; PHASE_4_PLAN sections 3.1, 7.1 and L28).

Hand-made logs only: the lab never reads the database in these tests. The four reference nets
must replay the flows they describe, the variants are ranked by frequency with ties by the variant
text, and the JSON report is written with sorted keys.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ct_conformance import lab, nets

FIT = ["po_create", "GR", "invoice", "clear"]
DEVIANT = ["po_create", "invoice", "GR", "clear"]


def test_four_reference_nets_exist_one_per_flow() -> None:
    assert nets.FLOWS == (
        "THREE_WAY_INV_AFTER_GR",
        "THREE_WAY_INV_BEFORE_GR",
        "TWO_WAY",
        "CONSIGNMENT",
    )
    assert nets.SEQUENCES["THREE_WAY_INV_AFTER_GR"] == ("po_create", "GR", "invoice", "clear")
    assert nets.SEQUENCES["THREE_WAY_INV_BEFORE_GR"] == ("po_create", "invoice", "GR", "clear")
    assert nets.SEQUENCES["TWO_WAY"] == ("po_create", "invoice", "clear")
    assert nets.SEQUENCES["CONSIGNMENT"] == ("po_create", "GR")


def test_an_unknown_flow_is_refused() -> None:
    with pytest.raises(ValueError, match="NOT_A_FLOW"):
        nets.flow_net("NOT_A_FLOW")


def test_a_flow_net_has_one_visible_transition_per_step() -> None:
    model = nets.flow_net("CONSIGNMENT")
    labels = sorted(t.label for t in model.net.transitions if t.label is not None)
    assert labels == ["GR", "po_create"]


def test_variants_are_ranked_by_count_then_by_text() -> None:
    traces = [["b"], ["a"], ["b"], ["c"], ["a"]]
    ranked = lab.variants(traces, top=10)
    assert [v.text for v in ranked] == ["a", "b", "c"]
    assert [v.count for v in ranked] == [2, 2, 1]


def test_top_n_keeps_only_the_first_n_variants() -> None:
    traces = [["x"], ["x"], ["y"], ["z"]]
    assert [v.text for v in lab.variants(traces, top=2)] == ["x", "y"]


def test_the_fitting_variant_replays_with_fitness_one() -> None:
    report = lab.analyse("THREE_WAY_INV_AFTER_GR", [FIT] * 4 + [DEVIANT], top=5, time_limit=10.0)
    fit = next(v for v in report["variants"] if v["variant"] == "po_create>GR>invoice>clear")
    assert fit["count"] == 4
    assert fit["token_fitness"] == 1.0
    assert fit["alignment_fitness"] == 1.0
    assert fit["alignment_cost"] == 0


def test_the_deviant_variant_replays_below_one() -> None:
    report = lab.analyse("THREE_WAY_INV_AFTER_GR", [FIT] * 4 + [DEVIANT], top=5, time_limit=10.0)
    deviant = next(v for v in report["variants"] if v["variant"] == "po_create>invoice>GR>clear")
    assert deviant["count"] == 1
    assert deviant["token_fitness"] < 1.0
    assert deviant["alignment_fitness"] < 1.0
    assert deviant["timed_out"] is False


def test_the_report_counts_traces_and_lists_variants_in_rank_order() -> None:
    report = lab.analyse("THREE_WAY_INV_AFTER_GR", [FIT] * 4 + [DEVIANT], top=5, time_limit=10.0)
    assert report["flow"] == "THREE_WAY_INV_AFTER_GR"
    assert report["traces"] == 5
    assert [v["variant"] for v in report["variants"]] == [
        "po_create>GR>invoice>clear",
        "po_create>invoice>GR>clear",
    ]


def test_the_report_file_is_written_with_sorted_keys(tmp_path: Path) -> None:
    report = lab.analyse("TWO_WAY", [["po_create", "invoice", "clear"]], top=1, time_limit=10.0)
    path = lab.write_report(report, tmp_path)
    assert path == tmp_path / "TWO_WAY.json"
    text = path.read_text(encoding="utf-8")
    assert text == json.dumps(report, sort_keys=True, indent=2) + "\n"
    assert json.loads(text) == report


def test_an_unknown_flow_in_analyse_is_refused() -> None:
    with pytest.raises(ValueError, match="NOT_A_FLOW"):
        lab.analyse("NOT_A_FLOW", [FIT], top=1, time_limit=10.0)


def test_labels_are_the_roles_and_goods_receipt() -> None:
    roles = {"po_create": ["Create Purchase Order Item"], "invoice": ["Record Invoice Receipt"]}
    rows = [
        ("item-1", "Create Purchase Order Item"),
        ("item-1", "Record Goods Receipt"),
        ("item-1", "Record Invoice Receipt"),
        ("item-1", "Clear Invoice"),
        ("item-2", "Record Invoice Receipt"),
    ]
    labelled = lab.traces_from_rows(rows, roles, goods_receipt="Record Goods Receipt")
    assert labelled == {
        "item-1": ["po_create", "GR", "invoice"],
        "item-2": ["invoice"],
    }


class _FakeCursor:
    def __init__(self, rows: list[tuple[str, str]], calls: list[tuple[str, object]]) -> None:
        self._rows = rows
        self._calls = calls

    def execute(self, sql: str, params: dict[str, object]) -> _FakeCursor:
        self._calls.append((sql, params))
        return self

    def fetchall(self) -> list[tuple[str, str]]:
        return self._rows


class _FakeConn:
    def __init__(self, rows: list[tuple[str, str]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, object]] = []
        self.closed = False

    def execute(self, sql: str, params: dict[str, object]) -> _FakeCursor:
        return _FakeCursor(self.rows, self.calls).execute(sql, params)

    def rollback(self) -> None:
        self.rollback_called = True

    def close(self) -> None:
        self.closed = True


ROLES = {
    "po_create": ["Create Purchase Order Item"],
    "invoice": ["Record Invoice Receipt"],
    "clear": ["Clear Invoice"],
}


def test_fetch_traces_sends_the_flow_and_the_step_names() -> None:
    conn = _FakeConn([("item-1", "Create Purchase Order Item"), ("item-1", "Clear Invoice")])
    traces = lab.fetch_traces(conn, "TWO_WAY", ROLES)  # type: ignore[arg-type]
    assert traces == {"item-1": ["po_create", "clear"]}
    _, params = conn.calls[0]
    assert params == {
        "flow": "TWO_WAY",
        "names": sorted(
            [
                "Clear Invoice",
                "Create Purchase Order Item",
                "Record Goods Receipt",
                "Record Invoice Receipt",
            ]
        ),
    }


def test_the_cli_refuses_an_unknown_flow_with_exit_code_two() -> None:
    with pytest.raises(SystemExit) as refused:
        lab.main(["--flow", "NOT_A_FLOW"])
    assert refused.value.code == 2


def test_the_cli_writes_the_report_of_the_database_traces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_logic import config, db

    conn = _FakeConn(
        [
            ("item-1", "Create Purchase Order Item"),
            ("item-1", "Record Invoice Receipt"),
            ("item-1", "Clear Invoice"),
        ]
    )
    monkeypatch.setattr(config, "load", lambda: (None, ROLES))
    monkeypatch.setattr(db, "connect_logic", lambda: conn)
    code = lab.main(["--flow", "TWO_WAY", "--variants", "3", "--out", str(tmp_path)])
    assert code == 0
    report = json.loads((tmp_path / "TWO_WAY.json").read_text(encoding="utf-8"))
    assert report["traces"] == 1
    assert report["variants"][0]["variant"] == "po_create>invoice>clear"
    assert report["variants"][0]["token_fitness"] == 1.0
    assert conn.closed is True


def test_the_cli_returns_one_when_the_database_is_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ct_logic import config, db

    def unreachable() -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(config, "load", lambda: (None, ROLES))
    monkeypatch.setattr(db, "connect_logic", unreachable)
    assert lab.main(["--flow", "TWO_WAY", "--out", str(tmp_path)]) == 1
    assert "RuntimeError: no database" in capsys.readouterr().out
