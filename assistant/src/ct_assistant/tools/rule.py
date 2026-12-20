"""The rule tool: a rule's version, whether its file matches the manifest hash, and its tables.

The manifest (logic/rules/manifest.json) maps each rule id to its file, version and sha256. The
file is read from the rules directory by its base name only, so a manifest cannot point outside it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from ct_assistant.tools.base import ToolArgumentError, ToolContext, ToolError
from ct_assistant.tools.objects import Object, field_entry

RULE_ID_PATTERN: Final = re.compile(r"[A-Z]{1,3}[0-9]{1,2}")


def _manifest(rules_dir: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((rules_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _decision_tables(body: bytes | None) -> list[str]:
    if body is None:
        return []
    try:
        data = json.loads(body)
    except ValueError:
        return []
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        return []
    return [
        str(node["name"])
        for node in nodes
        if isinstance(node, dict)
        and node.get("type") == "decisionTableNode"
        and isinstance(node.get("name"), str)
    ]


def rule_object(rules_dir: Path, rule_id: str) -> Object | None:
    """The rule as an object, or None when the manifest does not name it."""
    entry: Mapping[str, Any] | None = _manifest(rules_dir).get(rule_id)
    if entry is None:
        return None
    path = rules_dir / Path(str(entry.get("file", ""))).name
    try:
        body: bytes | None = path.read_bytes()
    except OSError:
        body = None
    matches = body is not None and hashlib.sha256(body).hexdigest() == str(entry.get("sha256"))
    return {
        "key": f"rule.{rule_id}",
        "object_type": "rule",
        "fields": {
            "version": field_entry(entry.get("version"), "derived"),
            "sha256_matches": field_entry("true" if matches else "false", "derived"),
            "decision_tables": field_entry(", ".join(_decision_tables(body)), "derived"),
        },
    }


def get_rule(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    rule_id = args["rule_id"]
    if RULE_ID_PATTERN.fullmatch(rule_id) is None:
        raise ToolArgumentError("rule_id is not a rule id")
    obj = rule_object(ctx.rules_dir, rule_id)
    if obj is None:
        raise ToolError("not a known rule")
    return {"object": obj}
