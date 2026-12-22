"""The agent benchmark (context_bench): grading, the tool loop, both arms' tools, the budget stop,
and the static report math. No network, no database, no credential: the model is a scripted fake
and the database is a fake connection."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import psycopg
import pytest

from ct_assistant.evals import context_bench as bench
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.evals.context_agent import (
    ANSWER_SCHEMA,
    MAX_TURNS,
    PREAMBLE,
    STOP_BAD_ANSWER,
    STOP_BUDGET,
    STOP_MAX_TOKENS,
    STOP_MAX_TURNS,
    FinalAnswer,
    ToolOutcome,
    parse_answer,
    run_agent,
)
from ct_assistant.evals.context_ontology import OntologyTools, tool_definitions
from ct_assistant.evals.context_raw import (
    DOC_PAGE_CHARS,
    OUTPUT_CHARS,
    ROW_LIMIT,
    RawTools,
    SqlRefused,
    check_sql,
    clip,
    doc_page,
    raw_tool_definitions,
    render_rows,
)
from ct_assistant.evals.context_report import (
    CallRecord,
    StaticArm,
    accuracy_delta_pp,
    build_static_report,
    change_pct,
    compare,
    render_live_markdown,
    render_static_markdown,
    saving_pct,
    static_estimate,
    summarise,
)
from ct_assistant.model.base import ModelCallError, ToolUse, Usage, make_response
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.pricing import cost_usd
from ct_knowledge.answer import MetricEvidence, ObjectEvidence

MODEL = "claude-sonnet-5-5"
REPO = Path(__file__).resolve().parents[2]


class Ticker:
    """A clock that advances a fixed step on every read, so timings are exact in tests."""

    def __init__(self, step: float = 0.25) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def final_json(answer_eur: object, text: str = "done", sources: list[str] | None = None) -> str:
    body = {"answer_eur": answer_eur, "answer_text": text, "sources": sources or []}
    return json.dumps(body)


def final(usage: Usage | None = None, text: str | None = None) -> Any:
    return make_response(
        model=MODEL,
        text=text if text is not None else final_json(14084.0, sources=["x"]),
        stop_reason="end_turn",
        usage=usage or Usage(input_tokens=10, output_tokens=5),
    )


def call_turn(
    name: str, use_id: str, usage: Usage | None = None, args: dict[str, Any] | None = None
) -> Any:
    return make_response(
        model=MODEL,
        tool_uses=(ToolUse(id=use_id, name=name, input=args or {}),),
        stop_reason="tool_use",
        usage=usage or Usage(input_tokens=100, output_tokens=20),
    )


class FakeRuntime:
    """A tool runtime that answers every call with the same outcome and records the calls."""

    def __init__(self, outcome: ToolOutcome | None = None) -> None:
        self.outcome = outcome or ToolOutcome("ok")
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "probe",
                "description": "d",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            }
        ]

    def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.calls.append((name, arguments))
        return self.outcome

    def close(self) -> None:
        self.closed = True


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.description: list[Any] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.statements.append((sql, params))
        self.description, self._rows = self.conn.respond(sql)

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        return self._rows[:size]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class FakeConn:
    """A psycopg-shaped connection. `respond` decides the result of each statement."""

    def __init__(self, respond: Callable[[str], tuple[list[Any] | None, list[tuple[Any, ...]]]]):
        self.respond = respond
        self.statements: list[tuple[str, Any]] = []
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def columns(*names: str) -> list[Any]:
    return [SimpleNamespace(name=name) for name in names]


def no_rows(sql: str) -> tuple[list[Any] | None, list[tuple[Any, ...]]]:
    return columns("x"), []


def write_questions(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def question_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "Q31",
        "kind": "structured",
        "question": "What is the total open invoice value in EUR for vendorID_0345?",
        "expected_value": "14084.00",
        "expected_fact": "open_invoices=2",
        "expected_doc_ids": [],
        "users": {"allowed": ["ct-admin", "ct-analyst"], "denied": ["ct-nobody"]},
    }
    row.update(overrides)
    return row


def bench_question(**overrides: Any) -> bench.BenchQuestion:
    fields: dict[str, Any] = {
        "id": "Q31",
        "kind": "structured",
        "text": "How much?",
        "expected_value": Decimal("14084.00"),
        "expected_fact": "",
        "expected_docs": (),
        "run_as": "ct-admin",
    }
    fields.update(overrides)
    return bench.BenchQuestion(**fields)


# --- grading -------------------------------------------------------------------------------------


def test_structured_grade_is_exact_to_the_cent() -> None:
    question = bench_question(expected_value=Decimal("14084.00"))
    assert bench.grade(question, FinalAnswer(Decimal("14084.004"), "", ())).correct
    assert bench.grade(question, FinalAnswer(Decimal("14084"), "", ())).correct
    assert not bench.grade(question, FinalAnswer(Decimal("14084.01"), "", ())).correct
    assert not bench.grade(question, FinalAnswer(None, "", ())).correct
    assert not bench.grade(question, None).correct
    assert bench.grade(question, None).rule == bench.STRUCTURED_RULE


def test_lookup_grade_needs_the_fact_and_every_expected_document() -> None:
    question = bench_question(
        kind="lookup",
        expected_value=None,
        expected_fact="po.bpi.companyID_0000.4508075829",
        expected_docs=("DOC-001484", "DOC-000002"),
    )
    good = FinalAnswer(
        None,
        "Referenced by PO po.bpi.companyID_0000.4508075829.",
        ("kl/DOC-001484.md", "kl/doc-000002.md"),
    )
    assert bench.grade(question, good).correct
    one_doc = FinalAnswer(None, "po.bpi.companyID_0000.4508075829", ("DOC-001484",))
    assert not bench.grade(question, one_doc).correct
    no_fact = FinalAnswer(None, "Some other purchase order.", ("DOC-001484", "DOC-000002"))
    assert not bench.grade(question, no_fact).correct
    assert not bench.grade(question, None).correct


def test_load_questions_selects_kinds_and_picks_the_identity(tmp_path: Path) -> None:
    path = write_questions(
        tmp_path / "q.jsonl",
        [
            question_row(),
            question_row(
                id="Q21",
                kind="lookup",
                expected_value=None,
                expected_fact="po.bpi.companyID_0000.4508075829",
                expected_doc_ids=["DOC-001484"],
                users={"allowed": ["ct-ap-clerk", "ct-approver"], "denied": ["ct-admin"]},
            ),
            question_row(id="Q46", kind="graph", expected_value=None),
        ],
    )
    loaded = bench.load_questions(path, ("structured", "lookup"))
    assert [q.id for q in loaded] == ["Q31", "Q21"]
    assert loaded[0].expected_value == Decimal("14084.00")
    assert loaded[0].run_as == "ct-admin"
    assert loaded[1].run_as == "ct-ap-clerk"
    assert loaded[1].expected_docs == ("DOC-001484",)


def test_load_questions_refuses_a_question_it_cannot_grade(tmp_path: Path) -> None:
    no_value = write_questions(tmp_path / "a.jsonl", [question_row(expected_value=None)])
    with pytest.raises(bench.UsageError, match="expected_value"):
        bench.load_questions(no_value, ("structured",))
    no_docs = write_questions(
        tmp_path / "b.jsonl", [question_row(id="Q21", kind="lookup", expected_doc_ids=[])]
    )
    with pytest.raises(bench.UsageError, match="expected_fact"):
        bench.load_questions(no_docs, ("lookup",))
    nobody = write_questions(
        tmp_path / "c.jsonl", [question_row(users={"allowed": [], "denied": []})]
    )
    with pytest.raises(bench.UsageError, match="allows no user"):
        bench.load_questions(nobody, ("structured",))


def test_kinds_and_budget_arguments_are_validated() -> None:
    assert bench.parse_kinds("structured, lookup") == ("structured", "lookup")
    for bad in ("graph", "", ","):
        with pytest.raises(bench.UsageError):
            bench.parse_kinds(bad)
    assert bench.parse_budget("10") == Decimal("10")
    for bad in ("0", "-1", "abc", "NaN", "Infinity"):
        with pytest.raises(bench.UsageError):
            bench.parse_budget(bad)


# --- the agent loop ------------------------------------------------------------------------------


def test_usage_and_cost_are_summed_over_every_turn() -> None:
    usages = [
        Usage(
            input_tokens=100,
            output_tokens=10,
            cache_creation_input_tokens=5,
            cache_read_input_tokens=50,
        ),
        Usage(input_tokens=200, output_tokens=30, cache_read_input_tokens=60),
        Usage(input_tokens=300, output_tokens=40),
    ]
    client = FakeClient(
        model=MODEL,
        script=[
            call_turn("list_tables", "t1", usages[0]),
            call_turn("run_sql", "t2", usages[1]),
            final(usages[2], text=final_json(14084.0, sources=["ont.invoice"])),
        ],
    )
    result = run_agent(
        client=client, model=MODEL, question="q", runtime=FakeRuntime(), clock=Ticker()
    )
    assert result.turns == 3
    assert result.usage.input_tokens == 600
    assert result.usage.output_tokens == 80
    assert result.usage.cache_creation_input_tokens == 5
    assert result.usage.cache_read_input_tokens == 110
    assert result.tool_calls == {"list_tables": 1, "run_sql": 1}
    assert result.cost_usd == sum((cost_usd(MODEL, u) for u in usages), Decimal("0"))
    assert result.answer is not None
    assert result.answer.answer_eur == Decimal("14084.00")
    assert result.error is None
    assert result.stop_reason == "end_turn"
    assert result.model_ms > 0 and result.tool_ms > 0 and result.wall_ms >= result.model_ms


def test_the_request_carries_the_shared_preamble_schema_and_tools() -> None:
    client = FakeClient(model=MODEL, script=[final()])
    runtime = FakeRuntime()
    run_agent(client=client, model=MODEL, question="q", runtime=runtime, clock=Ticker())
    request = client.requests[0]
    assert request.system == PREAMBLE
    assert request.output_schema == ANSWER_SCHEMA
    assert request.tools[0]["name"] == "probe"
    assert request.messages == [{"role": "user", "content": "q"}]


def test_tool_errors_go_back_to_the_model_as_error_results() -> None:
    client = FakeClient(model=MODEL, script=[call_turn("run_sql", "t1"), final()])
    runtime = FakeRuntime(ToolOutcome("refused", is_error=True))
    run_agent(client=client, model=MODEL, question="q", runtime=runtime, clock=Ticker())
    results = client.requests[1].messages[-1]["content"]
    assert results == [
        {"type": "tool_result", "tool_use_id": "t1", "content": "refused", "is_error": True}
    ]


def test_a_bad_final_answer_is_an_error_not_a_crash() -> None:
    client = FakeClient(model=MODEL, script=[final(text="the answer is 5")])
    result = run_agent(
        client=client, model=MODEL, question="q", runtime=FakeRuntime(), clock=Ticker()
    )
    assert result.error == STOP_BAD_ANSWER
    assert result.answer is None


def test_the_loop_stops_at_the_turn_limit() -> None:
    script = [call_turn("list_docs", f"t{index}") for index in range(MAX_TURNS)]
    client = FakeClient(model=MODEL, script=script)
    runtime = FakeRuntime()
    result = run_agent(client=client, model=MODEL, question="q", runtime=runtime, clock=Ticker())
    assert result.error == STOP_MAX_TURNS
    assert result.turns == MAX_TURNS == len(client.requests)
    assert result.tool_calls == {"list_docs": MAX_TURNS}


def test_a_model_error_is_recorded_without_its_message() -> None:
    client = FakeClient(model=MODEL, script=[ModelCallError("RateLimitError", 429)])
    result = run_agent(
        client=client, model=MODEL, question="q", runtime=FakeRuntime(), clock=Ticker()
    )
    assert result.error == "model_error:RateLimitError"
    assert result.turns == 0


def test_a_truncated_final_answer_is_an_error() -> None:
    truncated = make_response(model=MODEL, text="{", stop_reason="max_tokens", usage=Usage())
    result = run_agent(
        client=FakeClient(model=MODEL, script=[truncated]),
        model=MODEL,
        question="q",
        runtime=FakeRuntime(),
        clock=Ticker(),
    )
    assert result.error == STOP_MAX_TOKENS


def test_the_budget_refuses_the_first_call_before_it_is_sent() -> None:
    client = FakeClient(model=MODEL, script=[final()])
    result = run_agent(
        client=client,
        model=MODEL,
        question="q",
        runtime=FakeRuntime(),
        budget=EvalBudget(Decimal("0.001")),
        clock=Ticker(),
    )
    assert result.error == STOP_BUDGET
    assert result.turns == 0
    assert client.requests == []


def test_the_call_that_reaches_the_budget_is_the_last_one() -> None:
    expensive = Usage(input_tokens=10, output_tokens=100_000)
    client = FakeClient(model=MODEL, script=[call_turn("list_docs", "t1", expensive), final()])
    budget = EvalBudget(Decimal("0.5"))
    result = run_agent(
        client=client,
        model=MODEL,
        question="q",
        runtime=FakeRuntime(),
        budget=budget,
        clock=Ticker(),
    )
    assert result.error == STOP_BUDGET
    assert result.turns == 1
    assert len(client.requests) == 1
    assert budget.spent >= Decimal("0.5")


def test_parse_answer_accepts_only_the_three_fields() -> None:
    parsed = parse_answer(final_json(5, text="t", sources=["a"]))
    assert parsed == FinalAnswer(Decimal("5"), "t", ("a",))
    assert parse_answer(final_json(None)) is not None
    bad = [
        "not json",
        "[]",
        json.dumps({"answer_eur": 1, "answer_text": "t"}),
        json.dumps({"answer_eur": 1, "answer_text": "t", "sources": [], "extra": 1}),
        json.dumps({"answer_eur": True, "answer_text": "t", "sources": []}),
        json.dumps({"answer_eur": "1", "answer_text": "t", "sources": []}),
        json.dumps({"answer_eur": 1, "answer_text": 2, "sources": []}),
        json.dumps({"answer_eur": 1, "answer_text": "t", "sources": "a"}),
        json.dumps({"answer_eur": 1, "answer_text": "t", "sources": [1]}),
        '{"answer_eur": NaN, "answer_text": "t", "sources": []}',
    ]
    for text in bad:
        assert parse_answer(text) is None, text


# --- arm A: the SQL guard, output limits and the docs ---------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM kl.v_invoice",
        "select 1 from KL.x",
        'SELECT * FROM "kl".v',
        "SELECT * FROM " + "tra" + "iner.labels",  # noqa: S608 (test input, never run; split as gate7 does)
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM information_schema.columns",
        "SELECT 1; DROP TABLE raw.x",
        "UPDATE raw.x SET a = 1",
        "DELETE FROM ont.invoice",
        "SELECT 1 INTO scratch",
        "SHOW search_path",
        "",
    ],
)
def test_the_sql_guard_refuses_the_forbidden_and_the_writes(sql: str) -> None:
    with pytest.raises(SqlRefused):
        check_sql(sql)


def test_the_sql_guard_allows_one_plain_read() -> None:
    check_sql("SELECT vendor_code FROM ont.supplier LIMIT 5")
    check_sql("WITH x AS (SELECT 1 AS a) SELECT a FROM x")


def test_a_refused_statement_never_reaches_the_database() -> None:
    conn = FakeConn(no_rows)
    tools = RawTools(lambda: conn)
    outcome = tools.call("run_sql", {"sql": "SELECT * FROM kl.v_invoice"})
    assert outcome.is_error
    assert conn.statements == []


def test_run_sql_is_read_only_with_a_timeout_and_caps_the_rows() -> None:
    rows = [(index,) for index in range(60)]
    conn = FakeConn(lambda sql: (columns("n"), rows) if "FROM ont" in sql else no_rows(sql))
    tools = RawTools(lambda: conn)
    outcome = tools.call("run_sql", {"sql": "SELECT n FROM ont.supplier"})
    assert not outcome.is_error
    payload = json.loads(outcome.text)
    assert len(payload["rows"]) == ROW_LIMIT
    assert payload["more_rows"] is True
    assert [sql for sql, _ in conn.statements[:3]] == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL ROLE ct_assistant",
        "SET LOCAL statement_timeout = 5000",
    ]
    assert conn.statements[3] == ("SELECT n FROM ont.supplier", None)
    assert conn.rollbacks >= 2


def test_percent_signs_in_a_model_query_are_not_parsed_as_placeholders() -> None:
    conn = FakeConn(lambda sql: (columns("n"), [(1,)]))
    RawTools(lambda: conn).call("run_sql", {"sql": "SELECT n FROM ont.x WHERE n LIKE '%a%'"})
    assert conn.statements[3][1] is None


def test_output_is_cut_at_eight_thousand_characters() -> None:
    long_rows = [(("x" * 400),) for _ in range(40)]
    text = render_rows(["v"], long_rows, more=False)
    assert len(text) > OUTPUT_CHARS
    clipped = clip(text)
    assert clipped.startswith(text[:OUTPUT_CHARS])
    assert clipped.endswith(f"[output truncated at {OUTPUT_CHARS} characters]")
    assert clip("short") == "short"


def test_a_statement_without_columns_and_a_database_error_are_tool_errors() -> None:
    no_columns = FakeConn(lambda sql: (None, []))
    outcome = RawTools(lambda: no_columns).call("run_sql", {"sql": "SELECT 1 FROM ont.x"})
    assert outcome.is_error and "no columns" in outcome.text

    def broken(sql: str) -> tuple[list[Any] | None, list[tuple[Any, ...]]]:
        raise psycopg.OperationalError("boom")

    outcome = RawTools(lambda: FakeConn(broken)).call("run_sql", {"sql": "SELECT 1 FROM ont.x"})
    assert outcome.is_error
    assert outcome.text == "database error: OperationalError"


def test_list_tables_and_describe_table_check_their_arguments() -> None:
    conn = FakeConn(
        lambda sql: (
            (
                columns("table_name"),
                [("supplier",), ("invoice",)],
            )
            if "information_schema.tables" in sql
            else (
                columns("column_name", "data_type", "is_nullable"),
                [("id", "integer", "NO"), ("note", "text", "YES")],
            )
        )
    )
    tools = RawTools(lambda: conn)
    tables = json.loads(tools.call("list_tables", {"schema": "ont"}).text)
    assert tables == {"schema": "ont", "tables": ["supplier", "invoice"]}
    described = json.loads(
        tools.call("describe_table", {"schema": "ont", "table": "supplier"}).text
    )
    assert described["columns"][1] == {"name": "note", "type": "text", "nullable": True}
    assert tools.call("list_tables", {"schema": "kl"}).is_error
    assert tools.call("describe_table", {"schema": "ont", "table": "x;drop"}).is_error
    assert tools.call("describe_table", {"schema": "ont", "table": ""}).is_error


def test_describe_table_refuses_a_table_it_cannot_see() -> None:
    tools = RawTools(lambda: FakeConn(no_rows))
    outcome = tools.call("describe_table", {"schema": "raw", "table": "missing"})
    assert outcome.is_error
    assert "no table raw.missing" in outcome.text


def test_docs_are_listed_and_paged_at_eight_thousand_characters(tmp_path: Path) -> None:
    (tmp_path / "guide.md").write_text("a" * 20_000, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")
    tools = RawTools(lambda: FakeConn(no_rows), docs_dir=tmp_path)
    listing = json.loads(tools.call("list_docs", {}).text)
    assert listing == {"docs": [{"path": "guide.md", "chars": 20_000}]}
    first = tools.call("read_doc", {"path": "guide.md", "offset": 0}).text
    assert len(first) == DOC_PAGE_CHARS + len("\n[next offset: 8000]")
    assert first.endswith("[next offset: 8000]")
    last = tools.call("read_doc", {"path": "guide.md", "offset": 16_000}).text
    assert last == "a" * 4_000
    assert tools.call("read_doc", {"path": "guide.md", "offset": 20_001}).is_error
    assert tools.call("read_doc", {"path": "../guide.md", "offset": 0}).is_error
    assert tools.call("read_doc", {"path": "notes.txt", "offset": 0}).is_error
    assert tools.call("read_doc", {"path": "guide.md", "offset": -1}).is_error
    assert tools.call("read_doc", {"path": "guide.md", "offset": True}).is_error
    assert tools.call("list_docs", {"extra": 1}).is_error


def test_doc_page_reports_the_next_offset_only_when_there_is_more() -> None:
    assert doc_page("abc", 0) == ("abc", None)
    assert doc_page("a" * (DOC_PAGE_CHARS + 1), 0) == ("a" * DOC_PAGE_CHARS, DOC_PAGE_CHARS)


def test_raw_tools_reject_unknown_and_malformed_calls() -> None:
    tools = RawTools(lambda: FakeConn(no_rows))
    assert tools.call("drop_everything", {}).is_error
    assert tools.call("run_sql", {}).is_error
    assert tools.call("run_sql", {"sql": "   "}).is_error
    assert tools.call("list_tables", {"schema": 3}).is_error


def test_raw_tools_close_their_connection() -> None:
    conn = FakeConn(no_rows)
    tools = RawTools(lambda: conn)
    tools.call("list_tables", {"schema": "ont"})
    tools.close()
    assert conn.closed
    tools.close()


def test_the_raw_definitions_are_five_closed_tools() -> None:
    definitions = raw_tool_definitions()
    assert [d["name"] for d in definitions] == [
        "list_tables",
        "describe_table",
        "run_sql",
        "list_docs",
        "read_doc",
    ]
    for definition in definitions:
        assert definition["input_schema"]["additionalProperties"] is False


# --- arm B: the knowledge tools ------------------------------------------------------------------


def test_the_ontology_tools_are_the_three_mcp_tools_with_closed_schemas() -> None:
    definitions = tool_definitions()
    assert [d["name"] for d in definitions] == ["ask", "query_metric", "get_object"]
    for definition in definitions:
        assert definition["description"]
        assert definition["input_schema"]["additionalProperties"] is False
    assert definitions[0]["input_schema"]["required"] == ["question"]


class FakeService:
    """A knowledge service that records the scope and arguments of each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, tuple[Any, ...]]] = []

    def ask(self, scope: Any, question: str) -> Any:
        self.calls.append(("ask", scope, (question,)))
        return SimpleNamespace(to_dict=lambda: {"value": "14084.00", "question": question})

    def query_metric(self, scope: Any, name: str, params: Any = None) -> MetricEvidence:
        self.calls.append(("query_metric", scope, (name, params)))
        if name == "unknown":
            raise ValueError("unknown metric name")
        return MetricEvidence(
            name=name,
            view="kl.v_metric",
            rows=({"total_amount_eur": Decimal("5.50")},),
            value_column="total_amount_eur",
        )

    def get_object(self, scope: Any, kind: str, key: str) -> ObjectEvidence:
        self.calls.append(("get_object", scope, (kind, key)))
        return ObjectEvidence(kind=kind, key=key, found=False, fields={})


def test_ontology_calls_run_as_the_question_scope_and_return_json() -> None:
    service = FakeService()
    scope = object()
    tools = OntologyTools(service, scope)  # type: ignore[arg-type]
    answer = json.loads(tools.call("ask", {"question": "total?"}).text)
    assert answer == {"question": "total?", "value": "14084.00"}
    metric = json.loads(tools.call("query_metric", {"name": "invoices_on_hold"}).text)
    assert metric["value"] == "5.50"
    assert metric["rows"] == [{"total_amount_eur": "5.50"}]
    found = json.loads(tools.call("get_object", {"kind": "invoice", "key": "inv.x"}).text)
    assert found == {"found": False, "kind": "invoice", "key": "inv.x", "fields": {}}
    assert all(call[1] is scope for call in service.calls)
    assert service.calls[1][2] == ("invoices_on_hold", None)


class BrokenService(FakeService):
    def ask(self, scope: Any, question: str) -> Any:
        raise psycopg.OperationalError("the knowledge database is down")


def test_a_knowledge_database_error_is_a_tool_error() -> None:
    tools = OntologyTools(BrokenService(), object())  # type: ignore[arg-type]
    outcome = tools.call("ask", {"question": "total?"})
    assert outcome.is_error
    assert outcome.text == "database error: OperationalError"


def test_ontology_errors_come_back_as_tool_errors() -> None:
    tools = OntologyTools(FakeService(), object())  # type: ignore[arg-type]
    assert tools.call("query_metric", {"name": "unknown"}).is_error
    assert tools.call("ask", {"question": 5}).is_error
    assert tools.call("query_metric", {"name": "x", "params": ["bad"]}).is_error
    assert not tools.call("query_metric", {"name": "x", "params": {"supplier_code": "v"}}).is_error
    assert tools.call("drop", {}).is_error
    tools.close()
    assert [d["name"] for d in tools.definitions()] == ["ask", "query_metric", "get_object"]


# --- the live run, the budget stop and the CLI ---------------------------------------------------


class Decision:
    provider = "fake"
    reason = "test"


def test_run_live_interleaves_arms_per_question_and_repetition() -> None:
    questions = [
        bench_question(id="Q31", text="total for Q31", expected_value=Decimal("14084.00")),
        bench_question(id="Q32", text="total for Q32", expected_value=Decimal("411.00")),
    ]
    answers = {"total for Q31": final_json(14084.0), "total for Q32": final_json(412.0)}
    seen: list[str] = []

    class ByQuestion:
        provider = "fake"
        model = MODEL

        def create(self, request: Any) -> Any:
            question = request.messages[0]["content"]
            seen.append(question)
            return make_response(model=MODEL, text=answers[question], usage=Usage(input_tokens=1))

    run = bench.run_live(
        client=ByQuestion(),  # type: ignore[arg-type]
        model=MODEL,
        budget=EvalBudget(Decimal("10")),
        questions=questions,
        reps=2,
        raw=FakeRuntime(),
        ontology_for=lambda question: FakeRuntime(),
        clock=Ticker(),
    )
    assert not run.stopped
    assert [(r.rep, r.question_id, r.arm) for r in run.records] == [
        (1, "Q31", "raw"),
        (1, "Q31", "ontology"),
        (1, "Q32", "raw"),
        (1, "Q32", "ontology"),
        (2, "Q31", "raw"),
        (2, "Q31", "ontology"),
        (2, "Q32", "raw"),
        (2, "Q32", "ontology"),
    ]
    assert [r.correct for r in run.records[:4]] == [True, True, False, False]
    assert len(seen) == 8


def write_bench_inputs(tmp_path: Path) -> bench.Paths:
    questions = write_questions(tmp_path / "questions.jsonl", [question_row()])
    return bench.Paths(
        questions=questions,
        bench_json=REPO / "docs" / "evidence" / "gate8" / "bench.json",
        metrics=REPO / "knowledge" / "config" / "metrics.yaml",
        docs=REPO / "docs",
        out=tmp_path / "out",
    )


def test_the_budget_stop_writes_partial_results_and_exits_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench, "select_client", lambda settings: (FakeClient(MODEL), Decision()))
    monkeypatch.setattr(bench, "open_knowledge_service", lambda environ: object())
    paths = write_bench_inputs(tmp_path)
    environ = {"PG_APP_PASSWORD": "test-only", "ANTHROPIC_API_KEY": "test-only"}
    code = bench.main(
        ["--mode", "live", "--budget-usd", "0.0001", "--questions", "structured"],
        environ=environ,
        paths=paths,
    )
    assert code == bench.EXIT_BUDGET == 3
    written = sorted((paths.out).glob("live-*.json"))
    assert len(written) == 1
    report = json.loads(written[0].read_text(encoding="utf-8"))
    assert report["stopped"] is True
    assert report["stop_reason"] == STOP_BUDGET
    assert report["spent_usd"] == "0"
    assert len(report["records"]) == 1
    assert report["records"][0]["complete"] is False
    assert report["records"][0]["correct"] is None
    markdown = written[0].with_suffix(".md").read_text(encoding="utf-8")
    assert "Stopped early: budget" in markdown


def test_a_clean_live_run_through_main_writes_both_arms_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [
        make_response(model=MODEL, text=final_json(14084.0), usage=Usage(input_tokens=5))
        for _ in range(2)
    ]
    monkeypatch.setattr(
        bench, "select_client", lambda settings: (FakeClient(MODEL, answers), Decision())
    )
    monkeypatch.setattr(bench, "open_knowledge_service", lambda environ: object())
    paths = write_bench_inputs(tmp_path)
    environ = {"PG_APP_PASSWORD": "test-only", "ANTHROPIC_API_KEY": "test-only"}
    code = bench.main(
        ["--mode", "live", "--budget-usd", "10", "--questions", "structured"],
        environ=environ,
        paths=paths,
    )
    assert code == bench.EXIT_OK == 0
    (written,) = sorted(paths.out.glob("live-*.json"))
    report = json.loads(written.read_text(encoding="utf-8"))
    assert report["stopped"] is False
    assert report["arms"]["raw"]["accuracy"] == 1.0
    assert report["arms"]["ontology"]["accuracy"] == 1.0
    assert report["comparison_ontology_vs_raw"]["accuracy_delta_pp"] == 0.0
    assert [r["arm"] for r in report["records"]] == ["raw", "ontology"]
    assert all(r["correct"] is True for r in report["records"])


class CountingMessages:
    def __init__(self, counts: list[int]) -> None:
        self.counts = counts
        self.calls: list[dict[str, Any]] = []

    def count_tokens(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(input_tokens=self.counts[len(self.calls) - 1])


class CountingSdk:
    def __init__(self, counts: list[int]) -> None:
        self.messages = CountingMessages(counts)


def test_count_tokens_exact_sends_the_arm_context_and_returns_the_count() -> None:
    sdk = CountingSdk([123])
    tools = [{"name": "ask", "input_schema": {"type": "object"}}]
    count = bench.count_tokens_exact(
        sdk, MODEL, system="sys", tools=tools, knowledge="the knowledge"
    )
    assert count == 123
    call = sdk.messages.calls[0]
    assert call["model"] == MODEL
    assert call["system"] == "sys"
    assert call["tools"] == tools
    assert call["messages"] == [{"role": "user", "content": "the knowledge"}]


def test_count_tokens_exact_hides_the_request_on_an_api_error() -> None:
    class Broken:
        def count_tokens(self, **kwargs: Any) -> Any:
            raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))

    sdk = SimpleNamespace(messages=Broken())
    with pytest.raises(ModelCallError, match="APIConnectionError"):
        bench.count_tokens_exact(sdk, MODEL, system="s", tools=[], knowledge="k")


def test_exact_tokens_without_a_key_is_a_usage_error() -> None:
    no_key = SimpleNamespace(anthropic_api_key=None)
    with pytest.raises(bench.UsageError, match="ANTHROPIC_API_KEY"):
        bench.count_sdk(no_key)  # type: ignore[arg-type]


def test_static_mode_with_exact_tokens_reports_both_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [("ont", "supplier", "name", "text", "YES")]
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "a.md").write_text("doc text", encoding="utf-8")
    metrics = tmp_path / "metrics.yaml"
    metrics.write_text("metrics: {}", encoding="utf-8")
    bench_json = tmp_path / "bench.json"
    bench_json.write_text(json.dumps({"rows": []}), encoding="utf-8")
    questions = tmp_path / "q.jsonl"
    questions.write_text("", encoding="utf-8")
    paths = bench.Paths(
        questions=questions, bench_json=bench_json, metrics=metrics, docs=docs_dir, out=tmp_path
    )
    sdk = CountingSdk([1000, 90])
    monkeypatch.setattr(
        bench,
        "dataplane_settings",
        lambda: {"ANTHROPIC_API_KEY": "test-only", "PG_APP_PASSWORD": "test-only"},
    )
    monkeypatch.setattr(bench, "count_sdk", lambda settings: sdk)
    monkeypatch.setattr(
        bench.psycopg,
        "connect",
        lambda **kwargs: FakeConn(
            lambda sql: (columns("table_schema", "table_name", "column_name", "data_type"), rows)
        ),
    )
    monkeypatch.setattr(bench, "measured_figures", lambda data, source: None)
    report = bench.run_static_mode(paths, generated_at="t", exact_tokens=True)
    assert report["exact_tokens"]["raw"] == 1000
    assert report["exact_tokens"]["ontology"] == 90
    assert report["exact_tokens"]["total_saved_pct"] == 91.0
    assert len(sdk.messages.calls) == 2


def test_live_mode_without_a_credential_exits_two(tmp_path: Path) -> None:
    paths = write_bench_inputs(tmp_path)
    assert bench.main(["--mode", "live"], environ={}, paths=paths) == bench.EXIT_USAGE == 2


def test_static_mode_refuses_reps_and_bad_budgets_before_touching_anything(
    tmp_path: Path,
) -> None:
    paths = write_bench_inputs(tmp_path)
    assert bench.main(["--mode", "static", "--reps", "2"], environ={}, paths=paths) == 2
    assert bench.main(["--mode", "live", "--budget-usd", "-1"], environ={}, paths=paths) == 2
    assert bench.main(["--mode", "live", "--reps", "0"], environ={}, paths=paths) == 2
    assert bench.main(["--mode", "live", "--questions", "graph"], environ={}, paths=paths) == 2


def test_live_report_and_markdown_for_a_clean_run(tmp_path: Path) -> None:
    record = CallRecord(
        question_id="Q31",
        kind="structured",
        arm="raw",
        rep=1,
        run_as="ct-admin",
        complete=True,
        usage=Usage(input_tokens=50, output_tokens=5),
        turns=2,
        tool_calls={"run_sql": 1},
        model_ms=10.0,
        tool_ms=5.0,
        wall_ms=20.0,
        cost_usd=Decimal("0.0001"),
        answer_eur="14084.00",
        answer_text="ok",
        sources=("ont.invoice",),
        correct=True,
        grading=bench.STRUCTURED_RULE,
        stop_reason="end_turn",
        error=None,
    )
    run = bench.LiveRun(records=[record], stopped=False, stop_reason=None)
    report = bench.build_live_report(
        run=run,
        budget_usd=Decimal("10"),
        spent=Decimal("0.0001"),
        provider="anthropic",
        decision="auto: claude api",
        model=MODEL,
        reps=1,
        questions=[bench_question()],
        started_utc="2026-12-22T00:00:00+00:00",
    )
    assert report["arms"]["raw"]["accuracy"] == 1.0
    assert report["arms"]["ontology"]["complete"] == 0
    written = bench.write_outputs(tmp_path, "live-test", report, render_live_markdown(report))
    assert [p.name for p in written] == ["live-test.json", "live-test.md"]
    markdown = written[1].read_text(encoding="utf-8")
    assert "Stopped early" not in markdown
    assert "| Q31 | raw | 1 |" in markdown


# --- static report and the reporting math --------------------------------------------------------


def test_saving_and_change_percentages() -> None:
    assert saving_pct(100, 25) == 75.0
    assert saving_pct(10, 20) == -100.0
    assert change_pct(100, 125) == 25.0
    assert change_pct(200, 150) == -25.0
    assert saving_pct(0, 5) is None
    assert change_pct(None, 5) is None
    assert saving_pct(5, None) is None


def test_accuracy_delta_is_in_percentage_points() -> None:
    assert accuracy_delta_pp(0.2, 0.9) == 70.0
    assert accuracy_delta_pp(None, 0.9) is None


def test_estimate_divides_by_four_and_rounds_up() -> None:
    assert static_estimate(0) == 0
    assert static_estimate(1) == 1
    assert static_estimate(4) == 1
    assert static_estimate(5) == 2


def test_static_report_ratios_and_the_estimate_label() -> None:
    raw = StaticArm(
        "raw",
        system_chars=100,
        tool_chars=200,
        knowledge_chars=1700,
        knowledge_items={"columns": 3},
    )
    onto = StaticArm(
        "ontology",
        system_chars=100,
        tool_chars=100,
        knowledge_chars=400,
        knowledge_items={"metrics": 5},
    )
    report = build_static_report(
        [raw, onto], measured=None, sources={"docs": "docs/*.md"}, generated_at="t"
    )
    assert raw.total_chars == 2000
    ratios = report["ratios_ontology_vs_raw"]
    assert ratios["total_estimated_tokens_saved_pct"] == 70.0
    assert ratios["total_characters_saved_pct"] == 70.0
    assert ratios["tool_definition_estimated_tokens_saved_pct"] == 50.0
    assert report["arms"][0]["estimated_tokens"]["total"] == 500
    assert report["token_method"].startswith("ESTIMATE")
    markdown = render_static_markdown(report)
    assert "ESTIMATE" in markdown
    assert "A: raw data and docs" in markdown
    assert "## Gate 8 figures" not in markdown


def test_static_report_with_measured_figures_renders_them(tmp_path: Path) -> None:
    raw = StaticArm("raw", 1, 1, 1, {})
    onto = StaticArm("ontology", 1, 1, 1, {})
    measured = {
        "source": "docs/evidence/gate8/bench.json",
        "rows": [
            {
                "id": "B6",
                "change": "router",
                "structured_accuracy": 1.0,
                "p50_ms": 92.169,
                "p95_ms": 1257.892,
            }
        ],
        "routes": [{"route": "sql", "n": 60, "p50_ms": 103.2, "p95_ms": 145.6, "verdict": "FAIL"}],
    }
    report = build_static_report([raw, onto], measured=measured, sources={}, generated_at="t")
    markdown = render_static_markdown(report)
    assert "Gate 8 figures (copied, not measured by this run)" in markdown
    assert "| B6 | 1.00 | 92.17 | 1,257.89 | router |" in markdown
    assert "| sql | 60 | 103.20 | 145.60 | FAIL |" in markdown


def test_summaries_use_complete_calls_and_compare_the_arms() -> None:
    def rec(
        arm: str,
        correct: bool | None,
        *,
        complete: bool = True,
        wall: float = 100.0,
        prompt: int = 1000,
    ) -> CallRecord:
        return CallRecord(
            question_id="Q",
            kind="structured",
            arm=arm,
            rep=1,
            run_as="ct-admin",
            complete=complete,
            usage=Usage(input_tokens=prompt, output_tokens=10),
            turns=2,
            tool_calls={"ask": 1},
            model_ms=1.0,
            tool_ms=1.0,
            wall_ms=wall,
            cost_usd=Decimal("0.01"),
            answer_eur=None,
            answer_text=None,
            sources=(),
            correct=correct,
            grading="g",
            stop_reason=None,
            error=None,
        )

    raw = summarise(
        [rec("raw", True, wall=200), rec("raw", False, wall=400), rec("raw", True, complete=False)]
    )
    onto = summarise(
        [rec("ontology", True, wall=50, prompt=100), rec("ontology", True, wall=60, prompt=100)]
    )
    assert raw["complete"] == 2 and raw["accuracy"] == 0.5
    assert onto["accuracy"] == 1.0
    assert raw["tool_calls"] == {"ask": 2}
    assert raw["tokens"]["total"] == 2 * 1000 + 2 * 10
    assert raw["latency_ms"]["wall_p50"] == 200.0
    assert raw["latency_ms"]["wall_p95"] == 400.0
    result = compare(raw, onto)
    assert result["prompt_tokens_per_call_saved_pct"] == 90.0
    assert result["wall_p50_change_pct"] == -75.0
    assert result["accuracy_delta_pp"] == 50.0
    assert result["cost_per_call_saved_pct"] == 0.0


def test_empty_summaries_have_no_percentages_and_no_ratios() -> None:
    empty = summarise([])
    assert empty["accuracy"] is None
    assert empty["per_call"]["prompt_tokens"] is None
    assert empty["latency_ms"]["wall_p50"] is None
    result = compare(empty, empty)
    assert result["prompt_tokens_per_call_saved_pct"] is None
    assert result["accuracy_delta_pp"] is None


def test_measured_figures_are_read_from_the_gate8_evidence() -> None:
    bench_json = json.loads((REPO / "docs" / "evidence" / "gate8" / "bench.json").read_text())
    figures = bench.measured_figures(bench_json, "docs/evidence/gate8/bench.json")
    ids = [row["id"] for row in figures["rows"]]
    assert ids == ["B0", "B6", "B7"]
    accuracy = {row["id"]: row["structured_accuracy"] for row in figures["rows"]}
    assert accuracy == {"B0": 0.0, "B6": 1.0, "B7": 1.0}
    assert {route["route"] for route in figures["routes"]} >= {"hybrid", "sql", "lookup"}


def test_surface_lines_name_each_column_and_its_nullability() -> None:
    lines = bench.surface_lines(
        [("ont", "supplier", "id", "integer", "NO"), ("ont", "supplier", "note", "text", "YES")]
    )
    assert lines == ["ont.supplier.id integer", "ont.supplier.note text nullable"]


def test_read_surface_is_one_read_only_select() -> None:
    conn = FakeConn(lambda sql: (columns("a"), [("raw", "t", "c", "text", "NO")]))
    rows = bench.read_surface(conn)
    assert rows == [("raw", "t", "c", "text", "NO")]
    assert conn.statements[0][0] == "SET TRANSACTION READ ONLY"
    assert conn.statements[2][0].startswith("SELECT table_schema")
    assert conn.statements[2][1] == (["raw", "stg", "ont", "ops", "feat"],)
    assert conn.rollbacks == 1


def test_static_report_counts_the_surface_and_the_docs(tmp_path: Path) -> None:
    docs = {"a.md": "alpha", "b.md": "beta"}
    rows = [
        ("ont", "supplier", "id", "integer", "NO"),
        ("ont", "supplier", "name", "text", "YES"),
        ("ops", "queue", "id", "integer", "NO"),
    ]
    paths = bench.Paths(
        questions=tmp_path / "q.jsonl",
        bench_json=REPO / "docs" / "evidence" / "gate8" / "bench.json",
        metrics=REPO / "knowledge" / "config" / "metrics.yaml",
        docs=tmp_path,
        out=tmp_path,
    )
    report = bench.static_report(
        surface=rows,
        docs=docs,
        metrics_text="metrics: {}",
        metric_count=5,
        measured=None,
        paths=paths,
        generated_at="t",
    )
    raw_arm, onto_arm = report["arms"]
    assert raw_arm["knowledge_items"] == {"schemas": 5, "tables": 2, "columns": 3, "docs": 2}
    assert onto_arm["knowledge_items"] == {"metrics": 5}
    assert onto_arm["characters"]["knowledge"] == len("metrics: {}")
    assert (
        raw_arm["characters"]["system_and_output_schema"]
        == onto_arm["characters"]["system_and_output_schema"]
    )
    assert raw_arm["characters"]["system_and_output_schema"] == len(bench.static_system_text())
    assert bench.static_system_text().startswith(PREAMBLE)
    assert json.dumps(ANSWER_SCHEMA, sort_keys=True) in bench.static_system_text()
    assert report["mode"] == "static"


def test_write_outputs_creates_the_directory(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "out"
    written = bench.write_outputs(target, "static", {"a": 1}, "# md\n")
    assert json.loads(written[0].read_text(encoding="utf-8")) == {"a": 1}
    assert written[1].read_text(encoding="utf-8") == "# md\n"


def test_default_paths_point_into_the_repo() -> None:
    paths = bench.default_paths()
    assert paths.questions.name == "questions.jsonl"
    assert paths.out == REPO / "docs" / "evidence" / "agent-bench"
    assert Decimal("10") == bench.DEFAULT_BUDGET_USD
