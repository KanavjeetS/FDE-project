"""Per-stage timings for one request (PHASE_8_PLAN G8.4).

A recording collects the milliseconds of each named stage the request passes through. Stages nest
(the query embedding and the SQL sit inside retrieve), so a report reads the top-level stages and
the parts separately. A stage run outside any recording costs nothing and records nothing, so the
same code serves the MCP tool, the bench and the unit tests.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

_ACTIVE: ContextVar[dict[str, float] | None] = ContextVar("kl_stage_timings", default=None)
SERVER_TIMING: Final = "server-timing"
_ENTRY: Final = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*;\s*dur\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*")


@contextmanager
def recording() -> Iterator[dict[str, float]]:
    """A fresh set of stage timings for the enclosed work. An outer recording is restored on exit,
    so an inner call's stages never leak into the caller's figures."""
    stages: dict[str, float] = {}
    token = _ACTIVE.set(stages)
    try:
        yield stages
    finally:
        _ACTIVE.reset(token)


@contextmanager
def stage(name: str) -> Iterator[None]:
    """Time the enclosed block into the active recording under name, in milliseconds. A stage
    entered again in the same recording is added to its first figure."""
    stages = _ACTIVE.get()
    if stages is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        elapsed = (time.perf_counter() - started) * 1000
        stages[name] = round(stages.get(name, 0.0) + elapsed, 3)


def format_server_timing(stages: Mapping[str, float]) -> str:
    """The Server-Timing header value for these stages: `name;dur=ms`, comma separated."""
    return ", ".join(f"{name};dur={ms:g}" for name, ms in stages.items())


def parse_server_timing(value: str | None) -> dict[str, float]:
    """The stages in a Server-Timing header value. Entries that do not parse are skipped."""
    if not value:
        return {}
    parsed: dict[str, float] = {}
    for part in value.split(","):
        found = _ENTRY.fullmatch(part)
        if found is not None and math.isfinite(float(found.group(2))):
            parsed[found.group(1)] = float(found.group(2))
    return parsed
