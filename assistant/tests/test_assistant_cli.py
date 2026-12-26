"""The command line: run proposes, review decides; nothing here reaches a database (task 7.9)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from ct_assistant import cli
from ct_assistant.review import ActionsClient
from ct_assistant.run import RunResult
from ct_assistant.store import MemoryRunStore, RunRecord

RUN_ID = "ar-0123456789abcdef01234567"
TOKEN = "cli-test-token-not-real"  # noqa: S105 - test double, not a secret
SUBJECT = "inv.bpi.1001"


def _record(action: str = "HoldInvoice", status: str = "PROPOSED") -> RunRecord:
    params: dict[str, Any] = {"reason": "Quantity short."}
    draft = None
    target = SUBJECT
    if action == "OpenSupplierQuery":
        target = "sup.bpi.vendorID_0555"
        draft = {"to_supplier_key": target, "subject": "Query", "body": "Please confirm."}
        params = {}
    return RunRecord(
        run_id=RUN_ID,
        exception_id="exc.r1.inv.bpi.1001",
        case_ref=None,
        provider="anthropic",
        model="claude-sonnet-5-5",
        prompt_sha256="d" * 64,
        input={
            "request": {},
            "tool_calls": [],
            "tool_results": [
                {
                    "name": "get_supplier",
                    "result": {
                        "key": "sup.bpi.vendorID_0555",
                        "supplier_key": "sup.bpi.vendorID_0555",
                    },
                }
            ],
        },
        output={
            "facts": [],
            "diagnosis": "The invoice is above the receipt.",
            "proposed_action": {"type": action, "target_key": target, "params": params},
            "draft_email": draft,
            "missing_information": ["Goods receipt date"],
            "confidence": "MEDIUM",
            "cited_fact_ids": [],
        },
        validation={"ok": True},
        status=status,
        tokens_in=10,
        tokens_out=5,
        cost_usd=Decimal("0"),
        latency_ms=1,
    )


class Erp:
    def name_for(self, object_key: str, external_type: str) -> str | None:
        return "ACC-PINV-0001" if object_key == SUBJECT else None


class Actions:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/precheck"):
            return httpx.Response(200, json={"ok": True, "reason_code": "OK", "message": ""})
        return httpx.Response(
            202, json={"status": "accepted", "of_action_id": f"ai-{RUN_ID}", "duplicate": False}
        )

    def client(self) -> ActionsClient:
        return ActionsClient(
            base_url="http://actions.test", token=TOKEN, transport=httpx.MockTransport(self.handler)
        )

    def bodies(self) -> list[dict[str, Any]]:
        return [
            json.loads(r.content) for r in self.requests if not r.url.path.endswith("/precheck")
        ]


def _services(
    store: MemoryRunStore | None = None,
    actions: Actions | None = None,
    run_result: RunResult | None = None,
    calls: list[str] | None = None,
) -> tuple[cli.Services, MemoryRunStore, Actions]:
    store = store or MemoryRunStore()
    actions = actions or Actions()

    def run_exception(exception_id: str) -> RunResult:
        if calls is not None:
            calls.append(exception_id)
        assert run_result is not None
        return run_result

    services = cli.Services(
        store=store,
        actions=actions.client,
        erp=Erp(),
        run_exception=run_exception,
    )
    return services, store, actions


def _result(status: str = "PROPOSED", reason: str = "") -> RunResult:
    return RunResult(
        run_id=RUN_ID,
        status=status,
        reason=reason,
        output=None,
        violations=(),
        outside_registry=False,
        stop=None,
        tokens_in=1,
        tokens_out=1,
        cost_usd=Decimal("0"),
        latency_ms=1,
        model_calls=1,
        tool_rounds=0,
    )


def test_an_exception_id_gives_its_rule_and_subject() -> None:
    assert cli.parse_exception("exc.r1.poi.bpi.4507013184_00050") == (
        "R1",
        "poi.bpi.4507013184_00050",
    )
    assert cli.parse_exception("exc.dq1.inv.bpi.1") == ("DQ1", "inv.bpi.1")


@pytest.mark.parametrize("bad", ["exc.r9.inv.bpi.1", "inv.bpi.1", "exc.r1."])
def test_a_bad_exception_id_is_a_usage_error(bad: str) -> None:
    with pytest.raises(cli.UsageError):
        cli.parse_exception(bad)


def test_run_passes_the_exception_and_proposes_without_deciding(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    services, _, actions = _services(run_result=_result(), calls=calls)
    code = cli.main(["run", "--exception", "exc.r1.inv.bpi.1001"], environ={}, services=services)
    assert code == 0
    assert calls == ["exc.r1.inv.bpi.1001"]
    assert actions.requests == []
    assert "PROPOSED" in capsys.readouterr().out


def test_a_blocked_run_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    services, _, _ = _services(run_result=_result("BLOCKED", "VALIDATION"))
    code = cli.main(["run", "--exception", "exc.r1.inv.bpi.1001"], environ={}, services=services)
    assert code == 1
    assert "VALIDATION" in capsys.readouterr().out


def test_run_with_a_bad_exception_is_a_usage_error() -> None:
    services, _, _ = _services(run_result=_result())
    assert cli.main(["run", "--exception", "nope"], environ={}, services=services) == 2


def test_show_prints_the_proposal_for_reading(capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, _ = _services(store=store)
    code = cli.main(["review", "show", RUN_ID], environ={}, services=services)
    out = capsys.readouterr().out
    assert code == 0
    assert "HoldInvoice on inv.bpi.1001" in out
    assert "The invoice is above the receipt." in out
    assert "missing: Goods receipt date" in out


def test_show_of_an_unknown_run_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    services, _, _ = _services()
    assert cli.main(["review", "show", RUN_ID], environ={}, services=services) == 1
    assert "RUN_NOT_FOUND" in capsys.readouterr().err


def test_approve_records_the_decision_after_the_service_accepts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, actions = _services(store=store)
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one"], environ={}, services=services
    )
    assert code == 0
    assert store.rows[RUN_ID].status == "APPROVED"
    assert actions.bodies()[0]["actor_id"] == "analyst.one"
    assert f"of_action_id=ai-{RUN_ID}" in capsys.readouterr().out


def test_approve_by_an_invalid_person_is_refused_before_anything_happens() -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, actions = _services(store=store)
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "Analyst One"], environ={}, services=services
    )
    assert code == 2
    assert store.rows[RUN_ID].status == "PROPOSED"
    assert actions.requests == []


def test_a_refused_approval_exits_one_with_the_fixed_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MemoryRunStore()
    store.save(_record(status="BLOCKED"))
    services, _, _ = _services(store=store)
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one"], environ={}, services=services
    )
    assert code == 1
    assert "refused: RUN_NOT_PENDING" in capsys.readouterr().out


def test_reject_needs_a_note_and_records_it() -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, actions = _services(store=store)
    with pytest.raises(SystemExit) as missing:
        cli.main(
            ["review", "reject", RUN_ID, "--person", "analyst.one"], environ={}, services=services
        )
    assert missing.value.code == 2
    code = cli.main(
        ["review", "reject", RUN_ID, "--person", "analyst.one", "--note", "Receipt posted late."],
        environ={},
        services=services,
    )
    assert code == 0
    assert store.rows[RUN_ID].status == "REJECTED"
    assert store.verdicts[-1].note == "Receipt posted late."
    assert actions.requests == []


def test_edit_reads_the_json_edits_file(tmp_path: Path) -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, actions = _services(store=store)
    edits = tmp_path / "edits.json"
    edits.write_text(json.dumps({"reason": "Quantity short by 2 units."}), encoding="utf-8")
    code = cli.main(
        ["review", "edit", RUN_ID, "--person", "analyst.one", "--edits", str(edits)],
        environ={},
        services=services,
    )
    assert code == 0
    assert store.rows[RUN_ID].status == "EDITED"
    assert actions.bodies()[0]["params"]["reason"].startswith("Quantity short by 2 units.")


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"reason": 3}'])
def test_a_bad_edits_file_is_a_usage_error(tmp_path: Path, content: str) -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, _ = _services(store=store)
    edits = tmp_path / "edits.json"
    edits.write_text(content, encoding="utf-8")
    code = cli.main(
        ["review", "edit", RUN_ID, "--person", "analyst.one", "--edits", str(edits)],
        environ={},
        services=services,
    )
    assert code == 2
    assert store.rows[RUN_ID].status == "PROPOSED"


def test_send_reaches_the_supplier_query_as_confirm_send() -> None:
    store = MemoryRunStore()
    store.save(_record(action="OpenSupplierQuery"))
    services, _, actions = _services(store=store)
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one", "--send"],
        environ={},
        services=services,
    )
    assert code == 0
    assert actions.bodies()[0]["params"]["confirmSend"] is True


def test_a_malformed_run_id_is_a_usage_error() -> None:
    services, _, _ = _services()
    assert cli.main(["review", "show", "../../etc"], environ={}, services=services) == 2


def test_the_token_never_appears_in_the_output(capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryRunStore()
    store.save(_record())
    services, _, _ = _services(store=store)
    cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one"], environ={}, services=services
    )
    captured = capsys.readouterr()
    assert TOKEN not in captured.out and TOKEN not in captured.err


def test_missing_action_settings_are_a_usage_error_not_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MemoryRunStore()
    store.save(_record())

    def no_actions() -> ActionsClient:
        raise RuntimeError("ACTIONS_URL and ACTIONS_TOKEN must be set to approve or edit an action")

    services = cli.Services(
        store=store, actions=no_actions, erp=Erp(), run_exception=lambda _: _result()
    )
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one"], environ={}, services=services
    )
    assert code == 2
    assert "ACTIONS_URL" in capsys.readouterr().err
    assert store.rows[RUN_ID].status == "PROPOSED"


def test_cli_reports_pending_without_success_and_masks_database_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FailedSettlement(MemoryRunStore):
        def settle(self, run_id: str, attempt: int, outcome: str, reason: str = "") -> str:
            raise psycopg.OperationalError("private postgres DSN and token " + TOKEN)

    store = FailedSettlement()
    store.save(_record())
    services, _, actions = _services(store=store)
    code = cli.main(
        ["review", "approve", RUN_ID, "--person", "analyst.one"], environ={}, services=services
    )
    assert code == 1
    assert store.get(RUN_ID).status == "DISPATCH_PENDING"
    assert len(actions.bodies()) == 1
    output = capsys.readouterr()
    assert "DATABASE_UNAVAILABLE" in output.err
    assert TOKEN not in output.err
    assert "approved" not in output.out
    show = cli.main(["review", "show", RUN_ID], environ={}, services=services)
    assert show == 0
    assert "DISPATCH_PENDING" in capsys.readouterr().out
