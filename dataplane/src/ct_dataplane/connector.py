"""The connector contract (Phase 1, task 1.3; docs/CONNECTORS.md).

A connector reads one source system incrementally. From a saved cursor it yields, in order, one
item per source version: a ReadResult (an Envelope plus the cursor after it) or a RecordError
(a record it could not build, which the runner dead-letters). The runner owns retries,
checkpointing and writes, so connectors stay small and pure.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from ct_dataplane.envelope import Envelope


@dataclass(frozen=True)
class ReadResult:
    """One source version ready to write, and the cursor to save once it is written."""

    envelope: Envelope
    cursor: str


@dataclass(frozen=True)
class RecordError:
    """A source record the connector could not turn into an envelope."""

    source_uri: str
    error: str
    cursor: str


Item = ReadResult | RecordError


class Connector(Protocol):
    """Every connector provides a name, a discovery listing and an incremental reader."""

    name: str

    def discover(self) -> Iterable[str]:
        """Source URIs visible to the connector (used by operators and tests)."""
        ...

    def read_incremental(self, cursor: str | None) -> Iterable[Item]:
        """Items strictly after `cursor` (or all items when cursor is None), in source order."""
        ...
