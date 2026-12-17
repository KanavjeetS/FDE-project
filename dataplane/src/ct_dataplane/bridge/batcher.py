"""Groups bridge operations into bulk batches (Phase 2, task 2.17; spec section 2.5).

Pure: no I/O. A batcher carries one phase, object ("o") or link ("l"), because the bridge posts
every object batch before any link batch (the endpoints of a link must exist). A batch closes
when it holds `max_ops` operations or when one more operation would push its body past
`max_bytes` (the route accepts 4 MB; the margin keeps a batch well under it).

Batch ids are `<run id>.<phase><seq 4 digits>`, which matches the route's id pattern (B3).
Object batches carry `compareProperty: "ontHash"`; link batches carry none (links have no hash).
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

OBJECT_PHASE: Final[str] = "o"
LINK_PHASE: Final[str] = "l"
DELETE_PHASE: Final[str] = "delete"  # task 3.16: after the link upserts (fork patch 4b)
ROUTE_MAX_OPS: Final[int] = 1000
DEFAULT_MAX_BYTES: Final[int] = 3_500_000
COMPARE_PROPERTY: Final[str] = "ontHash"
_PHASE_OPS: Final[dict[str, frozenset[str]]] = {
    OBJECT_PHASE: frozenset({"upsertObject"}),
    LINK_PHASE: frozenset({"upsertLink"}),
    DELETE_PHASE: frozenset({"deleteObject", "deleteLink"}),
}


@dataclass(frozen=True)
class Batch:
    batch_id: str
    ops: tuple[dict[str, object], ...]
    body: bytes  # the JSON request body, exactly as posted


def new_run_id(now: datetime | None = None) -> str:
    """`br-<UTC time>-<4 hex>`: a run id that is safe in batch ids (only names batches and logs)."""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    return f"br-{moment.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"


def _dump(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _key_of(op: dict[str, object]) -> tuple[object, ...]:
    if op.get("op") in ("upsertObject", "deleteObject"):
        return ("object", op.get("type"), op.get("id"))
    return ("link", op.get("linkType"), op.get("from"), op.get("to"))


class Batcher:
    def __init__(
        self,
        run_id: str,
        phase: str,
        max_ops: int = ROUTE_MAX_OPS,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        if phase not in _PHASE_OPS:
            raise ValueError(f"unknown batch phase {phase!r}")
        if not 1 <= max_ops <= ROUTE_MAX_OPS:
            raise ValueError(f"max_ops must be 1..{ROUTE_MAX_OPS}: {max_ops}")
        self._run_id = run_id
        self._phase = phase
        self._max_ops = max_ops
        self._max_bytes = max_bytes
        self._emitted = 0
        self._ops: list[dict[str, object]] = []
        self._keys: set[tuple[object, ...]] = set()
        self._op_bytes = 0

    def add(self, op: dict[str, object]) -> Batch | None:
        """Adds one operation. Returns the batch that it closed, if adding it would overflow."""
        self._check_phase(op)
        key = _key_of(op)
        if key in self._keys:
            raise ValueError("a key appears twice in one batch")
        size = len(_dump(op).encode("utf-8")) + 1  # +1: the separating comma
        closed: Batch | None = None
        if self._ops and (
            len(self._ops) >= self._max_ops or self._projected_size(size) > self._max_bytes
        ):
            closed = self._emit()
        if self._projected_size(size) > self._max_bytes:
            raise ValueError("one operation does not fit in a batch")
        self._ops.append(op)
        self._keys.add(key)
        self._op_bytes += size
        return closed

    def flush(self) -> Batch | None:
        """Closes the open batch. None when it is empty."""
        if not self._ops:
            return None
        return self._emit()

    def _check_phase(self, op: dict[str, object]) -> None:
        if op.get("op") not in _PHASE_OPS[self._phase]:
            raise ValueError("an operation of the other phase was added to this batcher")

    def _batch_id(self, seq: int) -> str:
        return f"{self._run_id}.{self._phase}{seq:04d}"

    def _envelope(self, seq: int, ops: list[dict[str, object]]) -> dict[str, object]:
        envelope: dict[str, object] = {"batchId": self._batch_id(seq)}
        if self._phase == OBJECT_PHASE:
            envelope["compareProperty"] = COMPARE_PROPERTY
        envelope["operations"] = ops
        return envelope

    def _projected_size(self, extra: int) -> int:
        """Body bytes if one more operation of `extra` bytes were added to the open batch."""
        overhead = len(_dump(self._envelope(self._emitted + 1, [])).encode("utf-8"))
        return overhead + self._op_bytes + extra

    def _emit(self) -> Batch:
        seq = self._emitted + 1
        ops = list(self._ops)
        body = _dump(self._envelope(seq, ops)).encode("utf-8")
        batch = Batch(batch_id=self._batch_id(seq), ops=tuple(ops), body=body)
        self._emitted = seq
        self._ops = []
        self._keys = set()
        self._op_bytes = 0
        return batch
