"""The incremental runner (Phase 1, task 1.3).

One run reads a connector from its saved cursor and handles each item in order:

- a RecordError is dead-lettered at once (retrying a bad record never helps);
- a connector that raises while it reads ends the run: the failure is dead-lettered and the saved
  cursor stays at the last item written, so the next run starts from the same place;
- a ReadResult is written through the sink with retries; if every attempt fails it is
  dead-lettered with its attempt count;
- after every handled item the cursor is checkpointed, so a crash resumes at the next item.

Nothing before the saved cursor is read again. The sink reports a duplicate when the location's
latest version holds the same content, or when the envelope replays a stored version. Identical
content at another location is a new version that shares its content row (exact de-duplication,
DESIGN section 11); nothing is deleted.

The cursor is saved under (connector name, stream). Two instances of one connector type (two
folders, two doctypes) must run with different streams, or they would share one cursor. Dead
letters carry the cursor position; it and the error are redacted first (ADR-14).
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
from ct_dataplane.redact import redact_text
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
    stream: str = STREAM,
) -> RunSummary:
    new = 0
    duplicate = 0
    dead = 0
    cursor = cursors.get(connector.name, stream)

    def letter(source_uri: str, attempts: int, error: str, position: str | None) -> DeadLetter:
        shown = redact_text(position) if position is not None else None
        return DeadLetter(
            connector.name, redact_text(source_uri), load_id, attempts, redact_text(error), shown
        )

    items = iter(connector.read_incremental(cursor))
    while True:
        try:
            item = next(items)
        except StopIteration:
            break
        except Exception as exc:
            # A connector that raises cannot resume past the failure. Record it and end this run;
            # the saved cursor stays where the last good item left it, so the next run retries it.
            dead_letters.record(letter(f"{connector.name} stream", 1, str(exc), cursor))
            dead += 1
            break
        if isinstance(item, RecordError):
            dead_letters.record(letter(item.source_uri, 1, item.error, item.cursor))
            dead += 1
            cursor = item.cursor
            cursors.set(connector.name, stream, cursor, load_id)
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
            dead_letters.record(letter(envelope.source_uri, attempts, str(exc), item.cursor))
            dead += 1
        else:
            if written:
                new += 1
            else:
                duplicate += 1

        cursor = item.cursor
        cursors.set(connector.name, stream, cursor, load_id)

    return RunSummary(new=new, duplicate=duplicate, dead_lettered=dead, cursor=cursor)
