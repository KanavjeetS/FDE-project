"""Grant only an explicitly named disposable local fixture the benchmark's write behavior."""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from ct_knowledge.__main__ import server_config

_DB = re.compile(r"ct_bench_[a-z0-9_]{1,48}", re.ASCII)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def require_fixture(values: Mapping[str, str], requested: str) -> None:
    """Fail before any DB/network I/O. Localhost is a boundary, not proof of safe data."""
    if not _DB.fullmatch(requested) or values.get("PG_DB") != requested:
        raise ValueError("name a dedicated ct_bench_* database that exactly matches PG_DB")
    if values.get("PG_HOST", "localhost") not in LOCAL_HOSTS:
        raise ValueError("only a direct loopback PostgreSQL fixture is supported")
    if any(values.get(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise ValueError("PostgreSQL connection routing overrides are not supported")
    cfg = server_config(values)
    for url in (cfg.issuer, cfg.jwks_url):
        require_local_url(url)


def require_local_url(url: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in LOCAL_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("the benchmark identity provider must be an uncredentialed local URL")


def local_json(url: str, data: bytes | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
    """Direct localhost call: no environment proxy, redirects, token logging or unlimited reads."""
    require_local_url(url)
    parsed = urlsplit(url)
    factory = (
        http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    )
    connection = factory(parsed.hostname or "", parsed.port, timeout=timeout)
    try:
        headers = {"Content-Type": "application/x-www-form-urlencoded"} if data is not None else {}
        connection.request(
            "POST" if data is not None else "GET", parsed.path or "/", body=data, headers=headers
        )
        reply = connection.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"local identity fixture returned HTTP {reply.status}")
        body = reply.read(131073)
        if len(body) > 131072:
            raise ValueError("local identity fixture reply too large")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("local identity fixture must return a JSON object")
        return value
    finally:
        connection.close()


def verify_connected_fixture(connection: Any, expected: str) -> str:
    """A benign read on BOTH sessions precedes principal seeding or any cache mutation.

    A named database does not prove it contains only synthetic data. The operator must
    provision it specifically for this run and must not use a port-forward to any other host.
    """
    with connection.transaction(), connection.cursor() as cur:
        cur.execute(
            "SELECT current_database(), host(inet_server_addr()), current_setting('server_version')"
        )
        row = cur.fetchone()
    if row is None or row[0] != expected or row[1] not in {"127.0.0.1", "::1"}:
        raise ValueError(
            "connected database or server address is not the requested loopback fixture"
        )
    return str(row[2])
