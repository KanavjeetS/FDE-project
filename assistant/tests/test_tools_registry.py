"""Tool registry: strict closed schemas, argument checks, unknown tools (PHASE_7_PLAN D5, D6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ct_assistant.tools.base import ToolArgumentError, ToolContext, ToolError
from ct_assistant.tools.registry import REGISTRY, UnknownTool, call_tool, tool_definitions

EXPECTED_TOOLS = {
    "get_events",
    "get_exception",
    "get_goods_receipts",
    "get_invoice",
    "get_policy",
    "get_po",
    "get_po_item",
    "get_rule",
    "get_supplier",
    "search_correspondence",
}


class _NoDb:
    def fetch(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        raise AssertionError("no database access expected in this test")


def _ctx() -> ToolContext:
    return ToolContext(db=_NoDb(), rules_dir=Path("/nonexistent"))


def test_the_registry_holds_exactly_the_planned_read_only_tools() -> None:
    assert set(REGISTRY) == EXPECTED_TOOLS


def test_every_definition_is_strict_and_closed() -> None:
    definitions = tool_definitions()
    assert [d["name"] for d in definitions] == sorted(EXPECTED_TOOLS)
    for definition in definitions:
        assert definition["strict"] is True
        schema = definition["input_schema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])
        assert definition["description"]


def test_an_unknown_tool_name_is_refused() -> None:
    with pytest.raises(UnknownTool):
        call_tool(_ctx(), "release_invoice", {"invoice": "all"})


def test_an_extra_argument_is_refused_before_any_query() -> None:
    with pytest.raises(ToolArgumentError):
        call_tool(_ctx(), "get_invoice", {"invoice_key": "inv.bpi.1", "confirm": True})


def test_a_missing_argument_is_refused() -> None:
    with pytest.raises(ToolArgumentError):
        call_tool(_ctx(), "get_invoice", {})


def test_a_key_of_the_wrong_kind_is_refused() -> None:
    with pytest.raises(ToolArgumentError):
        call_tool(_ctx(), "get_invoice", {"invoice_key": "po.bpi.1"})


def test_an_overlong_key_is_refused() -> None:
    with pytest.raises(ToolArgumentError):
        call_tool(_ctx(), "get_po", {"po_key": "po." + "x" * 250})


def test_tool_errors_are_one_base_class() -> None:
    assert issubclass(ToolArgumentError, ToolError)
    assert issubclass(UnknownTool, ToolError)
