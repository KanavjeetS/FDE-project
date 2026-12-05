"""The incremental runner (Phase 1, task 1.3).

One run reads a connector from its saved cursor and handles each item in order:

- a RecordError is dead-lettered at once (retrying a bad record never helps);
- a ReadResult is written through the sink with retries; if every attempt fails it is
  dead-lettered with its attempt count;
- after every handled item the cursor is checkpointed, so a crash resumes at the next item.

Nothing before the saved cursor is read again. Identical content at another location is
counted as a duplicate by the sink (exact de-duplication, DESIGN section 11); it is never deleted.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from ct_dataplane.connector import Connector, RecordError
from ct_dataplane.cursor import CursorStore
from ct_dataplane.dead_letter import DeadLetter, DeadLetterSink
from ct_dataplane.envelope import Envelope
from ct_dataplane.retry import retry_call

STREAM = "incremental"


class EnvelopeSink(Protocol):
    def accept(self, envelope: Envelope) -> bool:
        """Store the envelope. True when its content was new, False when it was a duplicate."""
        ...


@dataclass(frozen=True)
class RunSummary:
    new: int
    duplicate: int
    dead_lettered: int
    cursor: str | None


def run_incremental(
    connector: Connector,
    *,
    load_id: str,
    sink: EnvelopeSink,
    cursors: CursorStore,
    dead_letters: DeadLetterSink,
    attempts: int,
    base: float,
    cap: float,
    rng: random.Random,
    sleep: Callable[[float], object] = time.sleep,
) -> RunSummary:
    new = 0
    duplicate = 0
    dead = 0
    cursor = cursors.get(connector.name, STREAM)

    for item in connector.read_incremental(cursor):
        if isinstance(item, RecordError):
            dead_letters.record(DeadLetter(connector.name, item.source_uri, load_id, 1, item.error))
            dead += 1
            cursor = item.cursor
            cursors.set(connector.name, STREAM, cursor, load_id)
            continue

        envelope = item.envelope
        try:
            written = retry_call(
                partial(sink.accept, envelope),
                attempts=attempts,
                base=base,
                cap=cap,
                rng=rng,
                sleep=sleep,
            )
        except Exception as exc:
            dead_letters.record(
                DeadLetter(connector.name, envelope.source_uri, load_id, attempts, str(exc))
            )
            dead += 1
        else:
            if written:
                new += 1
            else:
                duplicate += 1

        cursor = item.cursor
        cursors.set(connector.name, STREAM, cursor, load_id)

    return RunSummary(new=new, duplicate=duplicate, dead_lettered=dead, cursor=cursor)
