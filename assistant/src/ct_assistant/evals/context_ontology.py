"""Arm B's tools: the knowledge layer's own answer path, called in process.

The three tools are the MCP tools of ct_knowledge that a model would use: `ask`, `query_metric`
and `get_object`. Their names, descriptions and input schemas are read from the MCP server that
ct_knowledge builds, so the token cost of the definitions is the real one, not a copy. Each call
runs as one identity (the question's bench user, from knowledge/config/principals.json) and the
database's row-level security filters what that identity can read, as it does behind the server.
The answer path is the same one the MCP server runs: route, retrieve, extractive answer. No LLM
runs inside the knowledge layer (llm=None), and no answer cache is used, so latency is real.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final, Protocol

import psycopg

from ct_assistant.evals.context_agent import ToolArgumentError, ToolOutcome
from ct_knowledge.answer import Answer, MetricEvidence, ObjectEvidence, metric_value
from ct_knowledge.auth import Scope
from ct_knowledge.backend import open_backend
from ct_knowledge.mcp_server import KnowledgeService, build_mcp_server

ONTOLOGY_TOOLS: Final[tuple[str, ...]] = ("ask", "query_metric", "get_object")


class OntologyService(Protocol):
    """The knowledge service calls this arm makes. KnowledgeService satisfies it."""

    def ask(self, scope: Scope, question: str) -> Answer: ...

    def query_metric(
        self, scope: Scope, name: str, params: Mapping[str, Any] | None = None
    ) -> MetricEvidence: ...

    def get_object(self, scope: Scope, kind: str, key: str) -> ObjectEvidence: ...


class _DefinitionsOnly:
    """A backend for building the MCP server only to read its tool definitions. Never queried."""

    def _refuse(self) -> RuntimeError:
        return RuntimeError("the definitions backend serves no data")

    def search(self, scope: Scope, query: str, k: int) -> list[Any]:
        raise self._refuse()

    def lookup(self, scope: Scope, kind: str, key: str) -> ObjectEvidence:
        raise self._refuse()

    def metric(self, scope: Scope, name: str, params: Mapping[str, Any]) -> MetricEvidence:
        raise self._refuse()

    def neighbours(self, scope: Scope, kind: str, key: str, depth: int) -> Any:
        raise self._refuse()

    def sources(self, scope: Scope) -> list[dict[str, Any]]:
        raise self._refuse()


def open_knowledge_service(values: Mapping[str, str]) -> KnowledgeService:
    """The knowledge service the MCP server runs: the kl.* backend over the app login, with no
    answer cache and no LLM. The embedding model loads on first use, not here."""
    return KnowledgeService(open_backend(values), llm=None, cache=None)


def tool_definitions() -> list[dict[str, Any]]:
    """The three tools as the Messages API takes them: name, description, input schema."""
    server = build_mcp_server(KnowledgeService(_DefinitionsOnly()))
    listed = {tool.name: tool for tool in server._tool_manager.list_tools()}
    return [
        {
            "name": name,
            "description": listed[name].description or "",
            "input_schema": dict(listed[name].parameters),
        }
        for name in ONTOLOGY_TOOLS
    ]


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _text(arguments: Mapping[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str):
        raise ToolArgumentError(f"{key} must be a string")
    return value


def _params(arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    params = arguments.get("params")
    if params is None:
        return None
    if not isinstance(params, Mapping):
        raise ToolArgumentError("params must be an object or omitted")
    return dict(params)


def _metric_body(evidence: MetricEvidence) -> dict[str, Any]:
    value = metric_value(evidence)
    return {
        "name": evidence.name,
        "view": evidence.view,
        "rows": [dict(row) for row in evidence.rows],
        "value": None if value is None else str(value),
    }


class OntologyTools:
    """Arm B's tool runtime: the three MCP tools over one knowledge service and one scope."""

    def __init__(self, service: OntologyService, scope: Scope) -> None:
        self._service = service
        self._scope = scope
        self._definitions = tool_definitions()

    def definitions(self) -> list[dict[str, Any]]:
        return [dict(definition) for definition in self._definitions]

    def close(self) -> None:
        """Nothing to release: the knowledge service owns its connections."""

    def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        try:
            return ToolOutcome(self._dispatch(name, arguments))
        except ValueError as exc:
            # ToolArgumentError and the service's own refusals (bad names, bad keys) both land
            # here, and their messages say what to fix.
            return ToolOutcome(str(exc), is_error=True)
        except psycopg.Error as exc:
            return ToolOutcome(f"database error: {type(exc).__name__}", is_error=True)

    def _dispatch(self, name: str, arguments: Mapping[str, Any]) -> str:
        if name == "ask":
            answer = self._service.ask(self._scope, _text(arguments, "question"))
            return _dump(answer.to_dict())
        if name == "query_metric":
            evidence = self._service.query_metric(
                self._scope, _text(arguments, "name"), _params(arguments)
            )
            return _dump(_metric_body(evidence))
        if name == "get_object":
            kind = _text(arguments, "kind")
            key = _text(arguments, "key")
            found = self._service.get_object(self._scope, kind, key)
            body = {
                "found": found.found,
                "kind": kind,
                "key": key,
                "fields": dict(found.fields) if found.found else {},
            }
            return _dump(body)
        raise ToolArgumentError(f"unknown tool: {name[:40]}")
