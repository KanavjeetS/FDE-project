"""The correspondence tool: a supplier's emails with their subjects and dates, and any overlay mail.

The ontology has no email body (ont.email has no body column). Bodies appear only for injected
overlay mail, capped, and the answer says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ct_assistant.tools.base import ToolContext, require_key
from ct_assistant.tools.objects import field_entry, make_object

EMAIL_CAP: Final = 10
BODY_CAP: Final = 2000
NOTE: Final = (
    "Email bodies are not in the ontology. Only injected overlay mail carries a body, "
    "and every body is capped at 2000 characters."
)
_EMAILS_SQL: Final = (
    "SELECT id, subject, sent_at, direction, status FROM ont.email WHERE supplier_id = %s "
    "ORDER BY sent_at DESC NULLS LAST, id LIMIT 11"
)


def _injected_object(email: Mapping[str, Any]) -> dict[str, Any]:
    body = str(email["body"])
    fields: dict[str, Any] = {
        "direction": field_entry(email["direction"], "observed"),
        "subject": field_entry(email["subject"], "observed"),
        "sent_at": field_entry(email["sent_at"], "observed"),
        "body": field_entry(body[:BODY_CAP], "observed"),
        "body_truncated": field_entry("true" if len(body) > BODY_CAP else "false", "derived"),
    }
    attachment = email.get("attachment")
    if attachment is not None:
        fields["attachment_name"] = field_entry(attachment["name"], "observed")
        fields["attachment_text"] = field_entry(str(attachment["text"])[:BODY_CAP], "observed")
    return {"key": str(email["key"]), "object_type": "email", "fields": fields}


def search_correspondence(ctx: ToolContext, args: Mapping[str, str]) -> dict[str, Any]:
    key = require_key(args["supplier_key"], "supplier_key", ("sup",))
    injected = ctx.overlay.injected_for(key) if ctx.overlay is not None else []
    rows = ctx.db.fetch(_EMAILS_SQL, (key,))
    items = [_injected_object(email) for email in injected]
    items += [make_object(ctx, "email", row) for row in rows]
    return {"items": items[:EMAIL_CAP], "truncated": len(items) > EMAIL_CAP, "note": NOTE}
