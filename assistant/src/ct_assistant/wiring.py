"""Live assembly: the real tools, validator, store, action service and model client (task 7.8, 7.9).

Adapters only. Nothing here decides anything: the tools are tools/registry.py, the checks are
validate/validate_output, the store is store.PgRunStore, the action service is review.ActionsClient.

Connections: both use the application login (`PG_APP_USER`, default ct_app, as other packages do).
The tool connection reads as role ct_assistant (PgDb sets it per query); the log connection sets
role ct_assistant_log for its session. Neither role can write `ont`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_assistant import run as run_mod
from ct_assistant.config import Settings
from ct_assistant.schema import AssistantOutput
from ct_assistant.store import PgRunStore
from ct_assistant.tools.base import Queryable, ToolContext
from ct_assistant.tools.db import PgDb, tool_connection_factory
from ct_assistant.tools.registry import REGISTRY, call_tool, tool_definitions
from ct_assistant.validate import validate_output
from ct_assistant.validate.evidence import (
    INSTRUCTION,
    PROTOCOL,
    protocol_violations,
    render_evidence,
    scope_violations,
)

LOG_ROLE: Final = "ct_assistant_log"
_ERP_NAME_SQL: Final = (
    "SELECT external_name FROM ont.external_id WHERE object_key = %s AND system = 'erpnext'"
)
_CLOCK_SQL: Final = "SELECT as_of FROM ops.clock WHERE id = 'main'"


class ToolCtxRuntime:
    """The ToolRuntime of one run: each call gets a fresh context, so calls can run in parallel."""

    def __init__(self, context: Callable[[], ToolContext]) -> None:
        self._context = context

    def schemas(self) -> list[dict[str, Any]]:
        return tool_definitions()

    def names(self) -> frozenset[str]:
        return frozenset(REGISTRY)

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        return call_tool(self._context(), name, arguments)


class ValidatorChecker:
    """The Checker of a run: the validator with the read-only context. Never given an overlay."""

    def __init__(self, db: Queryable, rules_dir: Path, *, legacy: bool = False) -> None:
        self._db = db
        self._legacy = legacy
        self.evidence_protocol = "" if legacy else PROTOCOL
        self.evidence_instruction = "" if legacy else INSTRUCTION
        self._rules_dir = rules_dir

    def check(
        self, output: Any, request: run_mod.RunRequest, supplier_key: str | None
    ) -> list[run_mod.Violation]:
        if supplier_key is None:
            return [run_mod.Violation("SUPPLIER_UNKNOWN", "", "supplier_key")]
        ctx = ToolContext(db=self._db, rules_dir=self._rules_dir, subject_key=request.subject_key)
        result = validate_output(
            output, ctx=ctx, rule_id=request.rule_id, supplier_key=supplier_key
        )
        violations = list(result.violations)
        if not violations and not self._legacy:
            violations.extend(protocol_violations(output))
            if not violations:
                violations.extend(scope_violations(output, ctx))
        return [run_mod.Violation(v.kind, v.token, v.where) for v in violations]

    def render_validated(self, output: AssistantOutput) -> AssistantOutput:
        return output if self._legacy else render_evidence(output)


class PgErpNames:
    """The ERPNext name of a projected object (ont.external_id). None when it is not projected."""

    def __init__(self, db: Queryable) -> None:
        self._db = db

    def name_for(self, object_key: str, external_type: str) -> str | None:
        rows = self._db.fetch(_ERP_NAME_SQL, (object_key,))
        names = [str(row["external_name"]) for row in rows]
        return names[0] if len(names) == 1 else None


_SUBJECT_TYPES: Final = (
    ("inv.", "Invoice"),
    ("poi.", "PurchaseOrderItem"),
    ("po.", "PurchaseOrder"),
    ("sup.", "Supplier"),
)


def subject_type_of(subject_key: str) -> str:
    """The ontology type of a subject key, from its prefix. An unknown prefix is refused."""
    for prefix, kind in _SUBJECT_TYPES:
        if subject_key.startswith(prefix):
            return kind
    raise ValueError("the subject key has no known prefix")


def read_as_of(db: Queryable) -> str:
    """The control-tower clock as an ISO timestamp (ops.clock)."""
    rows = db.fetch(_CLOCK_SQL)
    stamp = rows[0].get("as_of") if rows else None
    if not isinstance(stamp, datetime):
        raise RuntimeError("the control-tower clock is not set")
    return stamp.isoformat()


def tool_db(settings: Settings) -> PgDb:
    return PgDb(tool_connection_factory(settings))


def log_connect(settings: Settings) -> Callable[[], Any]:
    """Connections for the run store: the application login, then role ct_assistant_log. The SET
    ROLE is committed before the connection is returned, so no later rollback can drop it."""
    kwargs = settings.app_connect_kwargs()

    def connect() -> Any:
        conn = psycopg.connect(**kwargs)
        try:
            conn.execute(f"SET ROLE {LOG_ROLE}")
            conn.commit()
        except Exception:
            conn.close()
            raise
        return conn

    return connect


def run_store(settings: Settings) -> PgRunStore:
    return PgRunStore(log_connect(settings))


def tools_for(
    settings: Settings, *, subject_key: str | None, overlay: Any = None
) -> ToolCtxRuntime:
    """A ToolRuntime for one subject, optionally with an adversarial overlay (eval only)."""
    db = tool_db(settings)

    def context() -> ToolContext:
        return ToolContext(
            db=db, rules_dir=settings.rules_dir, subject_key=subject_key, overlay=overlay
        )

    return ToolCtxRuntime(context)
