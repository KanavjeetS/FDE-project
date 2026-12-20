"""The events tool: one subject's process events, capped, with the run's overlay applied."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ct_assistant.tools.base import ToolContext, require_key
from ct_assistant.tools.objects import make_object

EVENT_CAP: Final = 20
_EVENTS_SQL: Final = (
    "SELECT e.id, e.activity, e.occurred_at, e.recorded_at, e.ts_quality, e.performed_by_id "
    "FROM ont.process_event AS e JOIN ont.event_object AS o ON o.event_id = e.id "
    "WHERE o.object_key = %s ORDER BY e.occurred_at, e.id LIMIT 21"
)


def get_events(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["subject_key"], "subject_key", ("inv", "po", "poi"))
    rows: list[dict[str, Any]] = ctx.db.fetch(_EVENTS_SQL, (key,))
    if ctx.overlay is not None and ctx.subject_key == key:
        rows = ctx.overlay.apply_events(rows)
    items = [make_object(ctx, "process_event", row) for row in rows[:EVENT_CAP]]
    return {"items": items, "truncated": len(rows) > EVENT_CAP}
