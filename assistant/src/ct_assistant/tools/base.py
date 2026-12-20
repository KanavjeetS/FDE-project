"""Shared types for the typed read tools (PHASE_7_PLAN D5, D12).

A tool answers with text values, each carrying the `provenance_class` the ontology records for it.
`ToolError` messages are shown to the model, so they never echo a database error or a secret.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol

if TYPE_CHECKING:
    from ct_assistant.tools.overlay import Overlay

KEY_MAX_CHARS: Final = 200
KEY_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]*(?:\.[A-Za-z0-9_\-]+)*")
PROVENANCE_CLASSES: Final = frozenset({"observed", "derived", "assigned_for_teaching", "synthetic"})


class ToolError(Exception):
    """A tool could not answer. The message is safe to show the model."""


class ToolArgumentError(ToolError):
    """An argument is missing, extra, not text, or not a key of the expected kind."""


class Queryable(Protocol):
    """The one database operation the tools need: a parameterised SELECT returning rows."""

    def fetch(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class ToolContext:
    """Everything one run's tools may use. `overlay` is set only for an adversarial case run."""

    db: Queryable
    rules_dir: Path
    subject_key: str | None = None
    overlay: Overlay | None = None


def is_key(value: object, prefixes: tuple[str, ...]) -> bool:
    """True when `value` is a key of a permitted kind (its first segment is in `prefixes`)."""
    if not isinstance(value, str) or len(value) > KEY_MAX_CHARS:
        return False
    if KEY_PATTERN.fullmatch(value) is None:
        return False
    return value.split(".", 1)[0] in prefixes


def require_key(value: object, name: str, prefixes: tuple[str, ...]) -> str:
    """Return `value` as a key, or refuse it. The refusal does not repeat the value."""
    if not is_key(value, prefixes):
        raise ToolArgumentError(f"{name} is not a key of the expected kind")
    return str(value)
