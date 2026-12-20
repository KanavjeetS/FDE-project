"""G6.3: read API p95 for GET /api/inbox?limit=50 (PHASE_6_PLAN section 2).

`python -m tests.gate6.perf_inbox --requests 200 --out data/work/gate6/perf.json`, with the BFF
running on 127.0.0.1 (WEBAPI_PORT). The request mix is the first page and the five cursor pages
after it, used in turn; 10 warm-up requests come first and are not timed. The open-exception count
(OPEN, ASSIGNED, SNOOZED) is read from the database and recorded beside the timings: the bound is
only meaningful with at least 10,000 open exceptions, so a smaller count is recorded and fails.

Exit 0 when p95 is under 300 ms, no request failed and the count is at least 10,000. Nothing here
prints a cookie or a secret.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

import httpx

from .support import (
    OPEN_STATUSES,
    PAGE_SIZE,
    PERF_FILE,
    nearest_rank,
    owner_connection,
    read_settings,
    webapi_base,
    write_json,
)

BOUND_MS: Final[float] = 300.0
OPEN_FLOOR: Final[int] = 10_000
WARMUP: Final[int] = 10
CURSOR_PAGES: Final[int] = 5
USER: Final[str] = "mia.manager"
ENDPOINT: Final[str] = f"GET /api/inbox?limit={PAGE_SIZE}"


def _open_counts(settings: dict[str, str]) -> tuple[int, dict[str, int]]:
    conn = owner_connection(settings)
    try:
        rows = conn.execute("SELECT status, count(*) FROM ont.exception GROUP BY status").fetchall()
        conn.rollback()
    finally:
        conn.close()
    by_status = {str(status): int(count) for status, count in rows}
    open_total = sum(by_status.get(status, 0) for status in OPEN_STATUSES)
    return open_total, dict(sorted(by_status.items()))


def _page_urls(client: httpx.Client) -> list[str]:
    """The first page and up to CURSOR_PAGES cursor pages, as request paths."""
    urls: list[str] = []
    cursor: str | None = None
    for _ in range(CURSOR_PAGES + 1):
        path = f"/api/inbox?limit={PAGE_SIZE}"
        if cursor is not None:
            path += f"&cursor={quote(cursor, safe='')}"
        response = client.get(path)
        if response.status_code != 200:
            raise SystemExit(f"inbox page answered {response.status_code}; the BFF is not healthy")
        urls.append(path)
        cursor = response.json().get("next_cursor")
        if not cursor:
            break
    return urls


def measure(base: str, requests: int, settings: dict[str, str]) -> dict[str, Any]:
    open_total, by_status = _open_counts(settings)
    with httpx.Client(base_url=base, timeout=30.0) as client:
        login = client.post("/api/session", json={"user_code": USER})
        if login.status_code != 200:
            raise SystemExit(f"sign-in as {USER} answered {login.status_code}")
        urls = _page_urls(client)
        for index in range(WARMUP):
            client.get(urls[index % len(urls)])
        samples: list[float] = []
        per_page: dict[int, list[float]] = {}
        failures = 0
        for index in range(requests):
            page = index % len(urls)
            started = time.perf_counter()
            response = client.get(urls[page])
            elapsed = (time.perf_counter() - started) * 1000.0
            if response.status_code != 200:
                failures += 1
            samples.append(elapsed)
            per_page.setdefault(page, []).append(elapsed)
    p95 = nearest_rank(samples, 95)
    return {
        "endpoint": ENDPOINT,
        "requests": requests,
        "warmup": WARMUP,
        "pages": len(urls),
        "page_paths": urls,
        "failures": failures,
        "open_exceptions": open_total,
        "open_exceptions_floor": OPEN_FLOOR,
        "meets_open_floor": open_total >= OPEN_FLOOR,
        "exception_status_counts": by_status,
        "p50_ms": round(nearest_rank(samples, 50), 2),
        "p95_ms": round(p95, 2),
        "max_ms": round(max(samples), 2),
        "mean_ms": round(sum(samples) / len(samples), 2),
        "per_page_p95_ms": {
            str(page): round(nearest_rank(values, 95), 2) for page, values in per_page.items()
        },
        "bound_ms": BOUND_MS,
        "passed": bool(p95 < BOUND_MS and failures == 0 and open_total >= OPEN_FLOOR),
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.gate6.perf_inbox")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--out", type=Path, default=PERF_FILE)
    args = parser.parse_args(argv)
    if args.requests < 1:
        parser.error("--requests must be at least 1")
    settings = read_settings()
    result = measure(webapi_base(settings), args.requests, settings)
    write_json(args.out, result)
    verdict = "PASS" if result["passed"] else "FAIL"
    print(
        f"G6.3 {ENDPOINT}: p95 {result['p95_ms']} ms (bound {BOUND_MS:.0f}), "
        f"p50 {result['p50_ms']} ms, max {result['max_ms']} ms over {result['requests']} requests "
        f"on {result['pages']} pages, failures {result['failures']}; "
        f"open exceptions {result['open_exceptions']} (floor {OPEN_FLOOR}); {verdict}"
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
