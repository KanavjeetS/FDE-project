"""The on-hold backfill (ADR-25) with a scripted connection: the plan follows the action history,
and ERPNext decides when the history is stale.

The rules under test: the latest EXECUTED hold or release per invoice decides; an undo is its own
EXECUTED action, so the latest one wins; UNDONE originals do not count; a dry run writes nothing;
an invoice already in step is not touched; a hold keeps the comment it has; an invoice whose ERPNext
on_hold contradicts the latest action is left as it is (Gate 5 releases holds in ERPNext outside the
action path, so the history can be stale); ERPNext is asked only about invoices that would change.
"""

from __future__ import annotations

from typing import Any, cast

from ct_actions.db import Connection
from ct_actions.ports import ErpDoc, ErpError
from ct_actions.reconcile_holds import (
    CLEAR_HOLD_SQL,
    LATEST_SQL,
    SET_HOLD_SQL,
    UNEXPLAINED_SQL,
    erp_on_hold_lookup,
    latest_of,
    reconcile,
)


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class Db:
    """Routes each statement to scripted rows. `invoices` maps an ERPNext name to (id, on_hold,
    hold_comment). Writes are recorded, not applied."""

    def __init__(
        self,
        latest: list[tuple[Any, ...]],
        invoices: dict[str, tuple[str, bool, str | None]],
        unexplained: int = 0,
    ) -> None:
        self.latest = latest
        self.invoices = invoices
        self.unexplained = unexplained
        self.writes: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _Result:
        if sql == LATEST_SQL:
            return _Result(self.latest)
        if "FROM ont.invoice WHERE erp_name" in sql:
            name = params[0]
            found = self.invoices.get(name)
            return _Result([] if found is None else [found])
        if sql == UNEXPLAINED_SQL:
            return _Result([(self.unexplained,)])
        self.writes.append((sql, params))
        return _Result([])


class ErpSpy:
    """Answers the ERPNext on_hold of each invoice from `held` (None: not in ERPNext) and records
    every name it is asked about."""

    def __init__(self, held: dict[str, bool | None]) -> None:
        self.held = held
        self.asked: list[str] = []

    def __call__(self, erp_name: str) -> bool | None:
        self.asked.append(erp_name)
        return self.held.get(erp_name)


def _conn(db: Db) -> Connection:
    return cast(Connection, db)


def _row(
    org: str, name: str, action_type: str, action_id: str, reason: str | None
) -> tuple[Any, ...]:
    return (org, name, action_type, action_id, reason)


def test_the_latest_query_takes_only_executed_holds_and_releases_by_audit_time() -> None:
    assert "a.state = 'EXECUTED'" in LATEST_SQL
    assert "a.action_type IN ('hold_invoice', 'release_invoice')" in LATEST_SQL
    assert "DISTINCT ON (org_id, target_key)" in LATEST_SQL
    assert "ORDER BY org_id, target_key, executed_at DESC" in LATEST_SQL


def test_latest_of_maps_a_hold_and_a_release() -> None:
    found = latest_of(
        [
            _row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup"),
            _row("org.ct.main", "ACC-PINV-2", "release_invoice", "act.ct.b", None),
        ]
    )
    assert [(item.erp_name, item.holds, item.reason) for item in found] == [
        ("ACC-PINV-1", True, "dup"),
        ("ACC-PINV-2", False, None),
    ]


def test_a_dry_run_plans_the_changes_and_writes_nothing() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup")],
        invoices={"ACC-PINV-1": ("inv.1", False, None)},
    )
    counts = reconcile(_conn(db), apply=False, erp_on_hold=ErpSpy({"ACC-PINV-1": True}))
    assert counts.would_change == 1
    assert counts.changed == 0
    assert db.writes == []


def test_apply_sets_a_hold_and_keeps_its_comment_by_coalesce() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup")],
        invoices={"ACC-PINV-1": ("inv.1", False, None)},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({"ACC-PINV-1": True}))
    assert counts.changed == 1
    assert db.writes == [(SET_HOLD_SQL, ("dup", "inv.1"))]
    assert "COALESCE(hold_comment, %s)" in SET_HOLD_SQL


def test_apply_clears_a_hold_whose_latest_action_is_a_release() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-2", "release_invoice", "act.ct.b", None)],
        invoices={"ACC-PINV-2": ("inv.2", True, "dup")},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({"ACC-PINV-2": False}))
    assert counts.changed == 1
    assert db.writes == [(CLEAR_HOLD_SQL, ("inv.2",))]


def test_an_invoice_already_in_step_is_not_written_and_erpnext_is_not_asked() -> None:
    db = Db(
        latest=[
            _row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup"),
            _row("org.ct.main", "ACC-PINV-2", "release_invoice", "act.ct.b", None),
        ],
        invoices={"ACC-PINV-1": ("inv.1", True, "dup"), "ACC-PINV-2": ("inv.2", False, None)},
    )
    erp = ErpSpy({})
    counts = reconcile(_conn(db), apply=True, erp_on_hold=erp)
    assert counts.already_in_step == 2
    assert db.writes == []
    assert erp.asked == []


def test_an_action_with_no_matching_invoice_is_counted_not_written() -> None:
    db = Db(
        latest=[_row("org.ct.main", "PINV-GONE", "hold_invoice", "act.ct.a", "dup")],
        invoices={},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({}))
    assert counts.no_invoice == 1
    assert db.writes == []


def test_a_hold_with_no_comment_and_no_reason_is_left_alone() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "  ")],
        invoices={"ACC-PINV-1": ("inv.1", False, None)},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({"ACC-PINV-1": True}))
    assert counts.hold_without_comment == 1
    assert counts.changed == 0
    assert db.writes == []


def test_an_excluded_invoice_is_left_alone_and_counted() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup")],
        invoices={"ACC-PINV-1": ("inv.1", False, None)},
    )
    erp = ErpSpy({})
    counts = reconcile(_conn(db), apply=True, erp_on_hold=erp, exclude=frozenset({"ACC-PINV-1"}))
    assert counts.excluded == 1
    assert counts.would_change == 0
    assert db.writes == []
    assert erp.asked == []


def test_a_held_invoice_with_no_action_history_is_reported_not_changed() -> None:
    db = Db(latest=[], invoices={}, unexplained=3)
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({}))
    assert counts.held_without_history == 3
    assert db.writes == []


def test_a_stale_hold_that_erpnext_has_released_is_not_written() -> None:
    # The Gate 5 case: a hold was EXECUTED, then its release was made in ERPNext outside the action
    # path. ERPNext says on_hold=0, so ont (false) stays in step and the backfill writes nothing.
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-2026-00018", "hold_invoice", "act.ct.a", "dup")],
        invoices={"ACC-PINV-2026-00018": ("inv.18", False, None)},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({"ACC-PINV-2026-00018": False}))
    assert counts.erp_disagrees == 1
    assert counts.would_change == 0
    assert counts.changed == 0
    assert db.writes == []


def test_a_release_that_erpnext_still_holds_is_not_written() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-3", "release_invoice", "act.ct.c", None)],
        invoices={"ACC-PINV-3": ("inv.3", True, "dup")},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({"ACC-PINV-3": True}))
    assert counts.erp_disagrees == 1
    assert counts.changed == 0
    assert db.writes == []


def test_an_invoice_erpnext_does_not_answer_for_is_not_written() -> None:
    db = Db(
        latest=[_row("org.ct.main", "ACC-PINV-4", "hold_invoice", "act.ct.d", "dup")],
        invoices={"ACC-PINV-4": ("inv.4", False, None)},
    )
    counts = reconcile(_conn(db), apply=True, erp_on_hold=ErpSpy({}))
    assert counts.erp_unknown == 1
    assert counts.changed == 0
    assert db.writes == []


def test_erpnext_is_asked_only_about_the_invoices_that_would_change() -> None:
    db = Db(
        latest=[
            _row("org.ct.main", "ACC-PINV-1", "hold_invoice", "act.ct.a", "dup"),
            _row("org.ct.main", "ACC-PINV-2", "hold_invoice", "act.ct.b", "dup"),
        ],
        invoices={"ACC-PINV-1": ("inv.1", True, "dup"), "ACC-PINV-2": ("inv.2", False, None)},
    )
    erp = ErpSpy({"ACC-PINV-2": True})
    counts = reconcile(_conn(db), apply=True, erp_on_hold=erp)
    assert erp.asked == ["ACC-PINV-2"]
    assert counts.changed == 1


def test_the_erpnext_lookup_reads_the_on_hold_flag_of_a_purchase_invoice() -> None:
    class _Erp:
        def __init__(self, data: dict[str, object] | None) -> None:
            self.data = data
            self.asked: list[tuple[str, str]] = []

        def get_doc(self, doctype: str, name: str) -> ErpDoc:
            self.asked.append((doctype, name))
            if self.data is None:
                raise ErpError("not_found", 404)
            return ErpDoc(doctype=doctype, name=name, modified="t", data=self.data)

    held = _Erp({"on_hold": 1})
    assert erp_on_hold_lookup(held)("ACC-PINV-9") is True
    assert held.asked == [("Purchase Invoice", "ACC-PINV-9")]
    assert erp_on_hold_lookup(_Erp({"on_hold": "0"}))("ACC-PINV-9") is False
    assert erp_on_hold_lookup(_Erp({"on_hold": None}))("ACC-PINV-9") is False
    assert erp_on_hold_lookup(_Erp(None))("ACC-PINV-9") is None


def test_the_unexplained_count_query_only_looks_at_executed_holds_and_releases() -> None:
    assert "a.state = 'EXECUTED'" in UNEXPLAINED_SQL
    assert "a.target_key = i.erp_name" in UNEXPLAINED_SQL
