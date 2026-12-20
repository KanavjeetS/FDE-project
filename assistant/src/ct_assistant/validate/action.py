"""The target state of a proposal and its static pre-check (PHASE_7_PLAN D7, D8)."""

from __future__ import annotations

from ct_assistant.actions_allowed import TargetState
from ct_assistant.tools.base import ToolContext
from ct_assistant.tools.reader import read_object


def target_state(ctx: ToolContext, target_key: str) -> TargetState:
    """What the database says about the target. An order is approved at status APPROVED."""
    obj = read_object(ctx, target_key)
    if obj is None:
        return TargetState(exists=False, on_hold=False, approved=False)
    fields = obj["fields"]
    on_hold = fields.get("on_hold", {}).get("value") == "true"
    approved = obj["object_type"] == "purchase_order" and (
        fields.get("status", {}).get("value") == "APPROVED"
    )
    return TargetState(exists=True, on_hold=on_hold, approved=approved)
