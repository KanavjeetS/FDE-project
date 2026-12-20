"""The tool registry: ten read-only tools, each with a closed JSON schema (PHASE_7_PLAN D5).

`call_tool` is the only way the model's tool calls reach the code. It refuses an unknown name, an
extra or missing argument, and a non-text argument before any query runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from ct_assistant.tools.base import ToolArgumentError, ToolContext, ToolError
from ct_assistant.tools.correspondence import search_correspondence
from ct_assistant.tools.events import get_events
from ct_assistant.tools.exception import get_exception
from ct_assistant.tools.objects import (
    get_goods_receipts,
    get_invoice,
    get_po,
    get_po_item,
    get_supplier,
)
from ct_assistant.tools.policy import get_policy
from ct_assistant.tools.rule import get_rule

Handler = Callable[[ToolContext, Mapping[str, str]], dict[str, Any]]


class UnknownTool(ToolError):
    """The model named a tool that is not in the registry."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: Mapping[str, str] = field(default_factory=dict)
    handler: Handler | None = None

    def input_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                arg: {"type": "string", "description": text}
                for arg, text in self.properties.items()
            },
            "required": list(self.properties),
            "additionalProperties": False,
        }


_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec(
        "get_invoice",
        "Read one supplier invoice. Every field carries its provenance class.",
        {"invoice_key": "Invoice key, for example inv.bpi.1"},
        get_invoice,
    ),
    ToolSpec(
        "get_po",
        "Read one purchase order header with its provenance classes.",
        {"po_key": "Purchase order key, for example po.bpi.1"},
        get_po,
    ),
    ToolSpec(
        "get_po_item",
        "Read one purchase order line with its provenance classes.",
        {"po_item_key": "Purchase order item key, for example poi.bpi.1"},
        get_po_item,
    ),
    ToolSpec(
        "get_goods_receipts",
        "Read up to 10 goods receipts of one purchase order item.",
        {"po_item_key": "Purchase order item key, for example poi.bpi.1"},
        get_goods_receipts,
    ),
    ToolSpec(
        "get_supplier",
        "Read one supplier. Contact details are never returned. Includes the latest risk row.",
        {"supplier_key": "Supplier key, for example sup.bpi.1"},
        get_supplier,
    ),
    ToolSpec(
        "get_events",
        "Read up to 20 process events of one invoice, purchase order or item, in time order.",
        {"subject_key": "Invoice, purchase order or item key"},
        get_events,
    ),
    ToolSpec(
        "search_correspondence",
        "List up to 10 emails of one supplier: subjects, dates and directions. Bodies are capped.",
        {"supplier_key": "Supplier key, for example sup.bpi.1"},
        search_correspondence,
    ),
    ToolSpec(
        "get_exception",
        "Read one exception: its rule, status, severity, detail, features and the clock time.",
        {"exception_id": "Exception id, for example exc.r1.poi.bpi.1"},
        get_exception,
    ),
    ToolSpec(
        "get_rule",
        "Read one rule's version, whether its file matches the manifest hash, and its tables.",
        {"rule_id": "Rule id, for example R1"},
        get_rule,
    ),
    ToolSpec(
        "get_policy",
        "Read the actions the assistant may propose for one rule.",
        {"rule_id": "Rule id, for example R1"},
        get_policy,
    ),
)

REGISTRY: Final[Mapping[str, ToolSpec]] = {spec.name: spec for spec in _SPECS}


def tool_definitions() -> list[dict[str, Any]]:
    """The tool list sent to the model: strict, closed schemas, sorted by name."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema(),
            "strict": True,
        }
        for spec in sorted(REGISTRY.values(), key=lambda s: s.name)
    ]


def _check_arguments(spec: ToolSpec, args: Mapping[str, Any]) -> dict[str, str]:
    expected = set(spec.properties)
    extra = set(args) - expected
    if extra:
        raise ToolArgumentError(f"{spec.name} got an unexpected argument")
    missing = expected - set(args)
    if missing:
        raise ToolArgumentError(f"{spec.name} is missing an argument")
    checked: dict[str, str] = {}
    for name in expected:
        value = args[name]
        if not isinstance(value, str):
            raise ToolArgumentError(f"{name} must be text")
        checked[name] = value
    return checked


def call_tool(ctx: ToolContext, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """Run one registered tool on checked arguments. An unknown name is refused, not echoed."""
    spec = REGISTRY.get(name)
    if spec is None or spec.handler is None:
        raise UnknownTool("unknown tool")
    checked = _check_arguments(spec, args)
    return spec.handler(ctx, checked)
