"""The policy tool: the actions the assistant may propose for a rule (actions_allowed, D7)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ct_assistant.actions_allowed import RULE_ACTIONS, allowed_actions
from ct_assistant.tools.base import ToolContext, ToolError
from ct_assistant.tools.objects import Object, field_entry


def policy_object(rule_id: str) -> Object | None:
    """The actions for one rule as an object, or None for a rule the policy does not know."""
    if rule_id not in RULE_ACTIONS:
        return None
    allowed = sorted(action.value for action in allowed_actions(rule_id))
    recommended = sorted(RULE_ACTIONS[rule_id])
    return {
        "key": f"policy.{rule_id}",
        "object_type": "policy",
        "fields": {
            "allowed_actions": field_entry(", ".join(allowed), "derived"),
            "rule_recommended_action": field_entry(", ".join(recommended) or "none", "derived"),
        },
    }


def get_policy(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    del ctx  # the policy is static: no database and no file is read
    obj = policy_object(args["rule_id"])
    if obj is None:
        raise ToolError("not a known rule")
    return {"object": obj}
