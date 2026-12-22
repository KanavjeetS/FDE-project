"""Arm A's tools: schema discovery, read-only SQL and the docs, with no semantic layer.

The model sees only what these five tools return. The schemas it may read are raw, stg, ont,
ops and feat. The knowledge schema (kl), the trainer schema, the Postgres catalogs and
information_schema are refused by the SQL guard, as is anything that is not one read. The guard
is a convenience: the real limits are the READ ONLY transaction, the 5 second statement timeout
and the login's grants. Rows are capped at 50 and the SQL output at 8,000 characters. Docs are
read in pages of 8,000 characters.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_assistant.evals.context_agent import ToolArgumentError, ToolOutcome
from ct_assistant.tools.db import ReadOnlyViolation, as_text, assert_read_only_sql

REPO_ROOT: Final = Path(__file__).resolve().parents[4]
DOCS_DIR: Final = REPO_ROOT / "docs"
SCHEMAS: Final[tuple[str, ...]] = ("raw", "stg", "ont", "ops", "feat")
# Every statement runs as the assistant's read role (migration 0015), the role the product's own
# read tools use. The owner login is a superuser that bypasses row security, and the app login
# (ct_app) sees only seven tables; the read role is the widest read the stack grants without it.
TOOL_ROLE: Final = "ct_assistant"
ROW_LIMIT: Final = 50
OUTPUT_CHARS: Final = 8_000
DOC_PAGE_CHARS: Final = 8_000
STATEMENT_TIMEOUT_MS: Final = 5_000
TABLE_NAME: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
# Refused before the database sees the text: the knowledge and trainer schemas, the catalogs.
FORBIDDEN_NAMES: Final = re.compile(r"\b(kl|trainer)\b|\bpg_|\binformation_schema\b", re.IGNORECASE)
TABLE_QUERY: Final = (
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW') ORDER BY table_name"
)
COLUMN_QUERY: Final = (
    "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
    "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position"
)
TOOL_SPECS: Final[tuple[dict[str, Any], ...]] = (
    {
        "name": "list_tables",
        "description": (
            "List the tables and views in one schema. Schemas: raw, stg, ont, ops, feat."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"schema": {"type": "string", "enum": list(SCHEMAS)}},
            "required": ["schema"],
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_table",
        "description": "List the columns of one table: name, data type and nullability.",
        "input_schema": {
            "type": "object",
            "properties": {
                "schema": {"type": "string", "enum": list(SCHEMAS)},
                "table": {"type": "string"},
            },
            "required": ["schema", "table"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_sql",
        "description": (
            "Run one read-only SELECT or WITH statement. At most 50 rows come back and the output "
            "is cut at 8,000 characters. Statement timeout 5 seconds."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_docs",
        "description": "List the project documents (docs/*.md) with their length in characters.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "read_doc",
        "description": "Read one page of 8,000 characters of a document from list_docs.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["path", "offset"],
            "additionalProperties": False,
        },
    },
)


def raw_tool_definitions() -> list[dict[str, Any]]:
    """Arm A's five tools as the Messages API takes them."""
    return [dict(spec) for spec in TOOL_SPECS]


class SqlRefused(ValueError):
    """The guard refused the statement. The message gives the rule, never the statement."""


def check_sql(sql: str) -> None:
    """Refuse a statement that names kl, trainer, a catalog, or is not one plain read."""
    if FORBIDDEN_NAMES.search(sql) is not None:
        raise SqlRefused("the statement names a schema this tool may not read")
    try:
        assert_read_only_sql(sql)
    except ReadOnlyViolation as exc:
        raise SqlRefused(str(exc)) from None


def clip(text: str, limit: int = OUTPUT_CHARS) -> str:
    """The text, cut at `limit` characters with a note that says it was cut."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[output truncated at {limit} characters]"


def render_rows(columns: Sequence[str], rows: Sequence[Sequence[object]], *, more: bool) -> str:
    """The SQL result as one JSON object, values as text (exact for money), clipped."""
    payload = {
        "columns": list(columns),
        "rows": [[as_text(value) for value in row] for row in rows],
        "more_rows": more,
        "row_limit": ROW_LIMIT,
    }
    return clip(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def doc_page(text: str, offset: int) -> tuple[str, int | None]:
    """One page of a document and the offset of the next page, or None at the end."""
    chunk = text[offset : offset + DOC_PAGE_CHARS]
    following = offset + DOC_PAGE_CHARS
    return chunk, (following if following < len(text) else None)


def _text_arg(arguments: Mapping[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"{key} must be a non-empty string")
    return value


def _int_arg(arguments: Mapping[str, Any], key: str) -> int:
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ToolArgumentError(f"{key} must be a whole number of 0 or more")
    return value


def _schema_arg(arguments: Mapping[str, Any]) -> str:
    schema = _text_arg(arguments, "schema")
    if schema not in SCHEMAS:
        raise ToolArgumentError(f"schema must be one of {', '.join(SCHEMAS)}")
    return schema


def _table_arg(arguments: Mapping[str, Any]) -> str:
    table = _text_arg(arguments, "table")
    if TABLE_NAME.fullmatch(table) is None:
        raise ToolArgumentError("table must be a plain identifier")
    return table


class RawTools:
    """Arm A's tool runtime. `connect` opens one psycopg connection as the assistant's read login;
    every statement runs in its own READ ONLY transaction, rolled back at the end."""

    def __init__(self, connect: Callable[[], Any], docs_dir: Path = DOCS_DIR) -> None:
        self._connect = connect
        self._conn: Any | None = None
        self._docs_dir = docs_dir

    def definitions(self) -> list[dict[str, Any]]:
        return raw_tool_definitions()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        handlers: dict[str, Callable[[Mapping[str, Any]], str]] = {
            "list_tables": self._list_tables,
            "describe_table": self._describe_table,
            "run_sql": self._run_sql,
            "list_docs": self._list_docs,
            "read_doc": self._read_doc,
        }
        handler = handlers.get(name)
        if handler is None:
            return ToolOutcome(f"unknown tool: {name[:40]}", is_error=True)
        try:
            return ToolOutcome(handler(arguments))
        except (ToolArgumentError, SqlRefused, LookupError) as exc:
            return ToolOutcome(str(exc), is_error=True)
        except psycopg.Error as exc:
            return ToolOutcome(f"database error: {type(exc).__name__}", is_error=True)

    def _open(self) -> Any:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def _query(self, sql: str, params: Sequence[Any] = ()) -> tuple[list[str], list[Any]]:
        """Run one statement read-only. Returns the column names and up to ROW_LIMIT + 1 rows (the
        extra row says there are more). The transaction is rolled back in every case."""
        conn = self._open()
        conn.rollback()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(f"SET LOCAL ROLE {TOOL_ROLE}")
                cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                # No parameters means no placeholder parsing, so a % in a model's LIKE stays as is.
                cur.execute(sql, tuple(params) if params else None)
                if cur.description is None:
                    raise ToolArgumentError("the statement returned no columns")
                names = [column.name for column in cur.description]
                return names, list(cur.fetchmany(ROW_LIMIT + 1))
        finally:
            conn.rollback()

    def _list_tables(self, arguments: Mapping[str, Any]) -> str:
        schema = _schema_arg(arguments)
        _, rows = self._query(TABLE_QUERY, [schema])
        return clip(json.dumps({"schema": schema, "tables": [row[0] for row in rows]}))

    def _describe_table(self, arguments: Mapping[str, Any]) -> str:
        schema = _schema_arg(arguments)
        table = _table_arg(arguments)
        _, rows = self._query(COLUMN_QUERY, [schema, table])
        if not rows:
            raise LookupError(f"no table {schema}.{table} is visible to this tool")
        columns = [
            {"name": name, "type": data_type, "nullable": nullable == "YES"}
            for name, data_type, nullable in rows
        ]
        return clip(json.dumps({"table": f"{schema}.{table}", "columns": columns}))

    def _run_sql(self, arguments: Mapping[str, Any]) -> str:
        sql = _text_arg(arguments, "sql")
        check_sql(sql)
        names, rows = self._query(sql)
        return render_rows(names, rows[:ROW_LIMIT], more=len(rows) > ROW_LIMIT)

    def _doc_names(self) -> list[str]:
        return sorted(path.name for path in self._docs_dir.glob("*.md") if path.is_file())

    def _list_docs(self, arguments: Mapping[str, Any]) -> str:
        if arguments:
            raise ToolArgumentError("list_docs takes no arguments")
        docs = [
            {
                "path": name,
                "chars": len((self._docs_dir / name).read_text(encoding="utf-8")),
            }
            for name in self._doc_names()
        ]
        return clip(json.dumps({"docs": docs}))

    def _read_doc(self, arguments: Mapping[str, Any]) -> str:
        name = _text_arg(arguments, "path")
        offset = _int_arg(arguments, "offset")
        if name not in self._doc_names():
            raise LookupError("path must be one of the names list_docs returns")
        text = (self._docs_dir / name).read_text(encoding="utf-8")
        if offset > len(text):
            raise ToolArgumentError("offset is past the end of the document")
        chunk, following = doc_page(text, offset)
        footer = "" if following is None else f"\n[next offset: {following}]"
        return chunk + footer
