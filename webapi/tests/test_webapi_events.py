"""Live updates (PHASE_6_PLAN W8): one database poll a second, `tick` and `inbox` events on change,
a heartbeat comment every 15 s, and an error event (not a crash) when the database is unavailable.

The repo has no async pytest plugin, so the async generator is driven with asyncio.run.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app
from ct_webapi.routes import events
from ct_webapi.routes.events import Snapshot, diff, event_stream, read_snapshot, sse_frame

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
BASE = Snapshot(
    as_of=T0,
    clock_updated_at=T0,
    last_run_id="logic-20261201T090000Z",
    last_run_finished_at=T0,
    last_triage_at=None,
)


def _snap(**changes: Any) -> Snapshot:
    values: dict[str, Any] = {
        "as_of": BASE.as_of,
        "clock_updated_at": BASE.clock_updated_at,
        "last_run_id": BASE.last_run_id,
        "last_run_finished_at": BASE.last_run_finished_at,
        "last_triage_at": BASE.last_triage_at,
    }
    values.update(changes)
    return Snapshot(**values)


def test_the_first_look_sends_a_tick_and_an_inbox_event() -> None:
    frames = diff(None, BASE)
    assert [name for name, _ in frames] == ["tick", "inbox"]
    assert frames[0][1] == {
        "as_of": "2026-12-01T09:00:00Z",
        "clock_updated_at": "2026-12-01T09:00:00Z",
        "last_run_id": "logic-20261201T090000Z",
        "last_run_finished_at": "2026-12-01T09:00:00Z",
    }
    assert frames[1][1] == {"last_run_id": "logic-20261201T090000Z", "last_triage_at": None}


def test_nothing_changed_sends_nothing() -> None:
    assert diff(BASE, _snap()) == []


def test_a_clock_change_sends_a_tick_only() -> None:
    frames = diff(BASE, _snap(clock_updated_at=T1))
    assert [name for name, _ in frames] == ["tick"]


def test_a_new_logic_run_sends_a_tick_and_an_inbox_event() -> None:
    frames = diff(BASE, _snap(last_run_id="logic-20261202T090000Z", last_run_finished_at=T1))
    assert [name for name, _ in frames] == ["tick", "inbox"]
    assert frames[1][1]["last_run_id"] == "logic-20261202T090000Z"


def test_a_triage_sends_an_inbox_event_only() -> None:
    frames = diff(BASE, _snap(last_triage_at=T1))
    assert [name for name, _ in frames] == ["inbox"]
    assert frames[0][1]["last_triage_at"] == "2026-12-02T09:00:00Z"


def test_a_frame_is_an_event_with_one_json_line() -> None:
    frame = sse_frame("inbox", {"a": 1})
    assert frame == 'event: inbox\ndata: {"a": 1}\n\n'
    assert json.loads(frame.split("data: ", 1)[1]) == {"a": 1}


def test_the_heartbeat_is_a_comment_line() -> None:
    assert events.HEARTBEAT == ": heartbeat\n\n"
    assert events.HEARTBEAT_S == 15
    assert events.POLL_S == 1.0


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def _no_sleep(_seconds: float) -> None:
    return None


async def _collect(stream: AsyncIterator[str]) -> list[str]:
    return [frame async for frame in stream]


def _poll_from(snapshots: list[Snapshot]) -> Any:
    queue = list(snapshots)

    async def poll() -> Snapshot:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return poll


async def _never_disconnected() -> bool:
    return False


def test_the_stream_sends_the_first_state_then_only_changes() -> None:
    poll = _poll_from([BASE, BASE, _snap(clock_updated_at=T1), _snap(clock_updated_at=T1)])
    frames = asyncio.run(
        _collect(event_stream(poll, _never_disconnected, sleep=_no_sleep, max_polls=4))
    )
    names = [frame.split("\n", 1)[0] for frame in frames]
    assert names == ["event: tick", "event: inbox", "event: tick"]


def test_a_quiet_stream_sends_a_heartbeat_after_fifteen_seconds() -> None:
    clock = _Clock()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    poll = _poll_from([BASE])
    frames = asyncio.run(
        _collect(event_stream(poll, _never_disconnected, sleep=sleep, clock=clock, max_polls=20))
    )
    assert frames.count(events.HEARTBEAT) >= 1
    assert frames.index(events.HEARTBEAT) == 2  # after the first state, once 15 s have passed


def test_a_disconnected_client_ends_the_stream() -> None:
    async def gone() -> bool:
        return True

    frames = asyncio.run(
        _collect(event_stream(_poll_from([BASE]), gone, sleep=_no_sleep, max_polls=5))
    )
    assert frames == []


def test_a_failed_poll_ends_the_stream_with_an_error_event() -> None:
    async def broken() -> Snapshot:
        raise RuntimeError("connection refused: 10.0.0.1 password=secret")

    frames = asyncio.run(
        _collect(event_stream(broken, _never_disconnected, sleep=_no_sleep, max_polls=3))
    )
    assert frames == ['event: error\ndata: {"reason_code": "DATABASE_UNAVAILABLE"}\n\n']
    assert "secret" not in "".join(frames)


def test_the_stream_stops_after_its_poll_limit() -> None:
    frames = asyncio.run(
        _collect(
            event_stream(_poll_from([BASE]), _never_disconnected, sleep=_no_sleep, max_polls=1)
        )
    )
    assert len(frames) == 2  # the first state, as tick and inbox


def test_read_snapshot_maps_the_row() -> None:
    row = (T0, T0, "logic-20261201T090000Z", T0, None)
    conn = FakeConn({"SELECT (SELECT as_of FROM ops.clock": [[row]]})
    assert read_snapshot(conn) == Snapshot(
        as_of=T0,
        clock_updated_at=T0,
        last_run_id="logic-20261201T090000Z",
        last_run_finished_at=T0,
        last_triage_at=None,
    )


def test_read_snapshot_with_no_clock_row_is_empty() -> None:
    conn = FakeConn({"SELECT (SELECT as_of FROM ops.clock": [[(None, None, None, None, None)]]})
    snap = read_snapshot(conn)
    assert snap.as_of is None
    assert snap.last_run_id is None


def test_the_events_route_needs_a_session() -> None:
    conn = FakeConn({})
    client = TestClient(create_app(make_settings(), pool=FakePool(conn)))
    assert client.get("/api/events").status_code == 401


def test_the_events_route_streams_the_first_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "MAX_POLLS", 1)
    conn = FakeConn({"SELECT (SELECT as_of FROM ops.clock": [[(T0, T0, "logic-x", T0, T1)]]})
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    response = client.get("/api/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert "event: tick" in response.text
    assert "event: inbox" in response.text
    assert '"last_triage_at": "2026-12-02T09:00:00Z"' in response.text


# --- the stream caps and the session check (review finding 3, MEDIUM) ---


def test_a_session_gets_two_streams_and_the_process_fifty() -> None:
    limiter = events.StreamLimiter(per_session=2, total=50)
    first = limiter.acquire("sess-a")
    second = limiter.acquire("sess-a")
    assert first is not None and second is not None
    assert limiter.acquire("sess-a") is None
    for index in range(48):
        assert limiter.acquire(f"sess-{index}") is not None
    assert limiter.acquire("sess-new") is None


def test_a_released_stream_frees_its_slot_and_a_second_release_does_nothing() -> None:
    limiter = events.StreamLimiter(per_session=2, total=50)
    first = limiter.acquire("sess-a")
    assert first is not None
    assert limiter.acquire("sess-a") is not None
    first.release()
    first.release()
    assert limiter.acquire("sess-a") is not None
    assert limiter.acquire("sess-a") is None


def test_the_events_route_answers_429_when_the_session_has_no_stream_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(events, "STREAMS", events.StreamLimiter(per_session=0, total=50))
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(FakeConn({}))))
    login(client, settings)
    response = client.get("/api/events")
    assert response.status_code == 429
    assert response.json() == {"reason_code": "TOO_MANY_STREAMS"}


def test_the_stream_closes_as_soon_as_the_session_has_expired() -> None:
    checks = iter([True, False])
    frames = asyncio.run(
        _collect(
            event_stream(
                _poll_from([BASE]),
                _never_disconnected,
                sleep=_no_sleep,
                signed_in=lambda: next(checks),
                max_polls=5,
            )
        )
    )
    assert len(frames) == 2  # the first look; the expiry is seen before the next poll


def test_an_expired_session_gets_no_frames_at_all() -> None:
    frames = asyncio.run(
        _collect(
            event_stream(
                _poll_from([BASE]),
                _never_disconnected,
                sleep=_no_sleep,
                signed_in=lambda: False,
                max_polls=5,
            )
        )
    )
    assert frames == []


def test_signing_in_again_does_not_buy_more_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    # the lease is per person: a new session (new CSRF) of the same person shares the two slots
    monkeypatch.setattr(events, "MAX_POLLS", 1)
    limiter = events.StreamLimiter(per_session=2, total=50)
    monkeypatch.setattr(events, "STREAMS", limiter)
    settings = make_settings()
    conn = FakeConn({"SELECT (SELECT as_of FROM ops.clock": [[(T0, T0, "logic-x", T0, T1)]]})
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    first = limiter.acquire("mia.manager")
    second = limiter.acquire("mia.manager")
    assert first is not None and second is not None
    login(client, settings)  # the same person, a new CSRF token
    response = client.get("/api/events")
    assert response.status_code == 429
    assert response.json() == {"reason_code": "TOO_MANY_STREAMS"}
    first.release()
    second.release()
