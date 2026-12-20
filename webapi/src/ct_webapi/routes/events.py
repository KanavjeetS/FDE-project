"""Live updates over Server-Sent Events (GET /api/events, PHASE_6_PLAN W8).

Once a second the stream reads four facts with one query: the clock, the last finished logic run,
and the newest triage. It sends `tick` when the clock or the last run changes, and `inbox` when a
run or a triage changes; the first look sends both. A `: heartbeat` comment goes out every 15 s
of silence. A failed read ends the stream with one `error` event and no detail (the client
reconnects). No LISTEN/NOTIFY is used.

Each stream holds a lease: at most MAX_STREAMS_PER_SESSION open per session and MAX_STREAMS_TOTAL
in the process, else 429 TOO_MANY_STREAMS (review finding 3). Before every poll the stream checks
that its session cookie is still unexpired, and ends when it is not.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from ct_webapi import auth
from ct_webapi.auth import SessionUser
from ct_webapi.deps import current_user, live_user
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso

router = APIRouter(prefix="/api", tags=["events"])

POLL_S: Final = 1.0
HEARTBEAT_S: Final = 15
HEARTBEAT: Final = ": heartbeat\n\n"
MAX_POLLS: int | None = None  # tests set a finite number; production streams until disconnect
MAX_STREAMS_PER_SESSION: Final = 2
MAX_STREAMS_TOTAL: Final = 50

SNAPSHOT_SQL = """
SELECT (SELECT as_of FROM ops.clock WHERE id = 'main'),
       (SELECT updated_at FROM ops.clock WHERE id = 'main'),
       (SELECT run_id FROM ops.logic_run WHERE finished_at IS NOT NULL
         ORDER BY finished_at DESC LIMIT 1),
       (SELECT finished_at FROM ops.logic_run WHERE finished_at IS NOT NULL
         ORDER BY finished_at DESC LIMIT 1),
       (SELECT max(updated_at) FROM ops.exception_triage)
"""


@dataclass(frozen=True)
class Snapshot:
    as_of: datetime | None
    clock_updated_at: datetime | None
    last_run_id: str | None
    last_run_finished_at: datetime | None
    last_triage_at: datetime | None


Frame = tuple[str, dict[str, Any]]


def read_snapshot(conn: Any) -> Snapshot:
    row = conn.execute(SNAPSHOT_SQL).fetchone()
    if row is None:
        return Snapshot(None, None, None, None, None)
    as_of, clock_updated, run_id, run_finished, triage = row
    return Snapshot(
        as_of=as_of,
        clock_updated_at=clock_updated,
        last_run_id=None if run_id is None else str(run_id),
        last_run_finished_at=run_finished,
        last_triage_at=triage,
    )


def diff(previous: Snapshot | None, current: Snapshot) -> list[Frame]:
    """The events for one look: everything on the first look, then only what changed."""
    if previous is None:
        return [_tick(current), _inbox(current)]
    frames: list[Frame] = []
    clock_moved = (
        previous.as_of != current.as_of
        or previous.clock_updated_at != current.clock_updated_at
        or previous.last_run_id != current.last_run_id
        or previous.last_run_finished_at != current.last_run_finished_at
    )
    if clock_moved:
        frames.append(_tick(current))
    inbox_moved = (
        previous.last_run_id != current.last_run_id
        or previous.last_triage_at != current.last_triage_at
    )
    if inbox_moved:
        frames.append(_inbox(current))
    return frames


def sse_frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _always_signed_in() -> bool:
    return True


class StreamLease:
    """One open stream's place in the limiter. `release` is safe to call more than once."""

    def __init__(self, limiter: StreamLimiter, session: str) -> None:
        self._limiter = limiter
        self._session = session
        self._held = True

    def release(self) -> None:
        self._limiter._release(self._session, self)

    def _take_back(self) -> bool:
        """True once, for the first release; the caller holds the limiter's lock."""
        held, self._held = self._held, False
        return held


class StreamLimiter:
    """Open event streams, at most `per_session` per session and `total` in the process."""

    def __init__(self, *, per_session: int, total: int) -> None:
        self._per_session = per_session
        self._total = total
        self._open: dict[str, int] = {}
        self._count = 0
        self._lock = threading.Lock()

    def acquire(self, session: str) -> StreamLease | None:
        """A lease for one more stream of `session`, or None when a cap is reached."""
        with self._lock:
            if self._count >= self._total or self._open.get(session, 0) >= self._per_session:
                return None
            self._count += 1
            self._open[session] = self._open.get(session, 0) + 1
        return StreamLease(self, session)

    def _release(self, session: str, lease: StreamLease) -> None:
        with self._lock:
            if not lease._take_back():
                return
            self._count -= 1
            left = self._open.get(session, 0) - 1
            if left > 0:
                self._open[session] = left
            else:
                self._open.pop(session, None)


STREAMS: StreamLimiter = StreamLimiter(per_session=MAX_STREAMS_PER_SESSION, total=MAX_STREAMS_TOTAL)


async def event_stream(
    poll: Callable[[], Awaitable[Snapshot]],
    disconnected: Callable[[], Awaitable[bool]],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_polls: int | None = None,
    signed_in: Callable[[], bool] = _always_signed_in,
) -> AsyncIterator[str]:
    """The SSE text of the stream. Ends when the client leaves, when the session has expired (it
    is checked before every poll), after `max_polls` (tests), or after one `error` event when a
    poll fails."""
    previous: Snapshot | None = None
    last_sent = clock()
    polls = 0
    while True:
        if await disconnected():
            return
        if not signed_in():
            return
        try:
            current = await poll()
        except Exception:
            yield sse_frame("error", {"reason_code": "DATABASE_UNAVAILABLE"})
            return
        frames = diff(previous, current)
        previous = current
        for event, data in frames:
            yield sse_frame(event, data)
            last_sent = clock()
        if not frames and clock() - last_sent >= HEARTBEAT_S:
            yield HEARTBEAT
            last_sent = clock()
        polls += 1
        if max_polls is not None and polls >= max_polls:
            return
        await sleep(POLL_S)


@router.get("/events")
async def events(
    request: Request,
    user: Annotated[SessionUser, Depends(current_user)],
) -> StreamingResponse:
    # the lease is per person: a fresh sign-in gives a new CSRF token, not two more slots
    lease = STREAMS.acquire(user.user_code)
    if lease is None:
        raise ApiError(429, "TOO_MANY_STREAMS")
    pool = request.app.state.pool
    app = request.app
    token = request.cookies.get(auth.SESSION_COOKIE, "")

    def read() -> Snapshot:
        with pool.connection() as conn:
            return read_snapshot(conn)

    async def poll() -> Snapshot:
        return await run_in_threadpool(read)

    def signed_in() -> bool:
        # also false once the session is signed out, so the stream ends at its next look
        return live_user(app, token) is not None

    stream = event_stream(
        poll,
        request.is_disconnected,
        max_polls=MAX_POLLS,
        signed_in=signed_in,
    )

    async def leased() -> AsyncIterator[str]:
        try:
            async for frame in stream:
                yield frame
        finally:
            lease.release()

    return StreamingResponse(
        leased(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        # a stream that never started still gives its lease back
        background=BackgroundTask(lease.release),
    )


def _tick(snap: Snapshot) -> Frame:
    return (
        "tick",
        {
            "as_of": iso(snap.as_of),
            "clock_updated_at": iso(snap.clock_updated_at),
            "last_run_id": snap.last_run_id,
            "last_run_finished_at": iso(snap.last_run_finished_at),
        },
    )


def _inbox(snap: Snapshot) -> Frame:
    return (
        "inbox",
        {"last_run_id": snap.last_run_id, "last_triage_at": iso(snap.last_triage_at)},
    )
