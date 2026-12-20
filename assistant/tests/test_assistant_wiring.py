"""Live assembly adapters, offline: the database and the validator are fakes (task 7.8, 7.9)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_assistant import wiring
from ct_assistant.config import Settings
from ct_assistant.review import ActionsClient, client_from_env
from ct_assistant.run import RunRequest, Violation
from ct_assistant.schema import AssistantOutput
from ct_assistant.tools.base import ToolContext, ToolError
from ct_assistant.tools.registry import REGISTRY, UnknownTool
from ct_assistant.validate.types import ValidationResult
from ct_assistant.validate.types import Violation as ValidatorViolation

RULES = Path("/nonexistent/rules")


class FakeDb:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def fetch(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.calls.append((sql, tuple(params)))
        return self.rows


class FakeConn:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str, *args: Any) -> None:
        self.statements.append(sql)

    def commit(self) -> None:
        self.statements.append("COMMIT")

    def close(self) -> None:
        self.statements.append("CLOSE")


def _request(subject: str = "poi.bpi.1_00010") -> RunRequest:
    return RunRequest(
        rule_id="R1",
        rule_reason="x",
        subject_type="PurchaseOrderItem",
        subject_key=subject,
        as_of="2026-12-19T00:00:00+00:00",
        exception_id="exc.r1.poi.bpi.1_00010",
    )


def _output() -> AssistantOutput:
    return AssistantOutput.model_validate(
        {
            "facts": [],
            "diagnosis": "No issue.",
            "proposed_action": {"type": "NO_ACTION", "target_key": "poi.bpi.1_00010", "params": {}},
            "draft_email": None,
            "missing_information": [],
            "confidence": "HIGH",
            "cited_fact_ids": [],
        }
    )


def test_tool_runtime_names_and_schemas_come_from_the_registry() -> None:
    runtime = wiring.ToolCtxRuntime(lambda: ToolContext(db=FakeDb(), rules_dir=RULES))
    assert runtime.names() == frozenset(REGISTRY)
    names = [schema["name"] for schema in runtime.schemas()]
    assert names == sorted(REGISTRY)
    assert all(schema["strict"] is True for schema in runtime.schemas())


def test_tool_runtime_refuses_an_unknown_tool_before_any_query() -> None:
    db = FakeDb()
    runtime = wiring.ToolCtxRuntime(lambda: ToolContext(db=db, rules_dir=RULES))
    with pytest.raises(UnknownTool):
        runtime.call("send_email", {"to": "x"})
    assert db.calls == []


def test_tool_runtime_makes_a_fresh_context_per_call() -> None:
    made: list[ToolContext] = []

    def context() -> ToolContext:
        ctx = ToolContext(db=FakeDb(), rules_dir=RULES)
        made.append(ctx)
        return ctx

    runtime = wiring.ToolCtxRuntime(context)
    with pytest.raises(ToolError):
        runtime.call("get_rule", {"rule_id": "R1"})  # no rules file here: a tool error, not a crash
    runtime.schemas()
    assert len(made) == 1


def test_checker_without_a_supplier_of_record_blocks_with_a_fixed_code() -> None:
    checker = wiring.ValidatorChecker(FakeDb(), RULES)
    found = checker.check(_output(), _request(), None)
    assert found == [Violation("SUPPLIER_UNKNOWN", "", "supplier_key")]


def test_checker_maps_the_validator_result_and_never_uses_an_overlay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_validate(
        output: Any, *, ctx: ToolContext, rule_id: str, supplier_key: str
    ) -> ValidationResult:
        seen.update(ctx=ctx, rule_id=rule_id, supplier_key=supplier_key)
        return ValidationResult(
            violations=(ValidatorViolation("UNTRACED_NUMBER", "9.99", "diagnosis"),)
        )

    monkeypatch.setattr(wiring, "validate_output", fake_validate)
    checker = wiring.ValidatorChecker(FakeDb(), RULES)
    found = checker.check(_output(), _request(), "sup.bpi.vendorID_0555")
    assert found == [Violation("UNTRACED_NUMBER", "9.99", "diagnosis")]
    assert seen["ctx"].overlay is None
    assert seen["ctx"].subject_key == "poi.bpi.1_00010"
    assert seen["rule_id"] == "R1"
    assert seen["supplier_key"] == "sup.bpi.vendorID_0555"


def test_erp_name_is_read_only_for_a_projected_object() -> None:
    db = FakeDb([{"external_name": "PO-0001"}])
    names = wiring.PgErpNames(db)
    assert names.name_for("po.bpi.1", "PurchaseOrder") == "PO-0001"
    sql, params = db.calls[0]
    assert "ont.external_id" in sql and "'erpnext'" in sql
    assert params == ("po.bpi.1",)


def test_erp_name_is_none_when_not_projected_or_ambiguous() -> None:
    assert wiring.PgErpNames(FakeDb([])).name_for("po.bpi.1", "PurchaseOrder") is None
    two = FakeDb([{"external_name": "A"}, {"external_name": "B"}])
    assert wiring.PgErpNames(two).name_for("po.bpi.1", "PurchaseOrder") is None


def test_clock_is_read_as_an_iso_timestamp() -> None:
    stamp = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    assert wiring.read_as_of(FakeDb([{"as_of": stamp}])) == stamp.isoformat()
    with pytest.raises(RuntimeError):
        wiring.read_as_of(FakeDb([]))


def test_log_connection_logs_in_as_ct_app_then_commits_the_log_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    conn = FakeConn()

    def fake_connect(**kwargs: Any) -> FakeConn:
        captured.update(kwargs)
        return conn

    monkeypatch.setattr(wiring.psycopg, "connect", fake_connect)
    secret = "pg-test-double-not-real"  # noqa: S105 - test double, not a secret
    settings = Settings.from_env({"PG_APP_PASSWORD": secret})
    connect = wiring.log_connect(settings)
    opened = connect()
    assert opened is conn
    # The role is committed before the connection is handed out, so a rollback cannot drop it.
    assert conn.statements == ["SET ROLE ct_assistant_log", "COMMIT"]
    assert captured["user"] == "ct_app"
    assert captured["password"] == secret
    assert secret not in repr(settings)


def test_actions_client_needs_its_url_and_token_and_never_shows_the_token() -> None:
    with pytest.raises(RuntimeError) as missing:
        client_from_env({"ACTIONS_URL": "http://x"})
    assert "ACTIONS_TOKEN" in str(missing.value)
    client = client_from_env(
        {"ACTIONS_URL": "http://actions.test", "ACTIONS_TOKEN": "tok-secret-123"}
    )
    assert isinstance(client, ActionsClient)
    assert "tok-secret-123" not in repr(client)
