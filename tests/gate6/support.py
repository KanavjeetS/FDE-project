"""Shared helpers of the Gate 6 checks (Phase 6, task 6.10). Nothing here prints a secret.

Settings come from the repo's .env, then the process environment (the order tests/conftest.py uses).
ERPNext is read the way Gate 5 reads it (tests/gate5/gate5_support.py): learner1 is reached from
inside the backend container, because the host cannot reach learner1 by name (the frontend proxy
answers every request for the default site).
"""

from __future__ import annotations

import base64
import json
import math
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import psycopg

REPO: Final[Path] = Path(__file__).resolve().parents[2]
EVIDENCE: Final[Path] = REPO / "data" / "work" / "gate6"
TARGET_FILE: Final[Path] = EVIDENCE / "target.json"
E2E_FILE: Final[Path] = EVIDENCE / "e2e.json"
PERF_FILE: Final[Path] = EVIDENCE / "perf.json"
PAGE_SIZE: Final[int] = 50
DEFAULT_WEBAPI_PORT: Final[str] = "8090"
DEFAULT_ACTIONS_PORT: Final[int] = 8099
OPEN_STATUSES: Final[tuple[str, ...]] = ("OPEN", "ASSIGNED", "SNOOZED")

# The Gate 5 helpers live in tests/gate5 (a sibling package, not installed). Make them importable
# from every entry point: `python -m tests.gate6.<module>` from the repo root, and pytest, which
# puts tests/ on the path for tests/gate6.
_TESTS: Final[Path] = REPO / "tests"
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from gate5.gate5_support import (  # noqa: E402 - needs the path set above
    comments_of,
    container_id,
    credentials_of,
    erp_http,
    read_doc,
    settings_for,
)

# Re-exported for the other Gate 6 modules, which import them from here.
__all__ = ["comments_of", "read_doc"]

Connection = psycopg.Connection[tuple[object, ...]]


def read_settings(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """.env first, then the process environment, which wins (as tests/conftest.py does)."""
    merged: dict[str, str] = {}
    env_file = REPO / ".env"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.split(" #", 1)[0].strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            merged[key.strip()] = value.strip()
    merged.update(os.environ if environ is None else environ)
    return merged


def webapi_base(settings: Mapping[str, str]) -> str:
    """The BFF address on this machine (loopback only, as ct_webapi binds)."""
    return f"http://127.0.0.1:{settings.get('WEBAPI_PORT') or DEFAULT_WEBAPI_PORT}"


def actions_base(settings: Mapping[str, str]) -> str:
    """The action service address the BFF calls. The gate script sets ACTIONS_URL to this host."""
    return settings.get("ACTIONS_URL") or f"http://127.0.0.1:{DEFAULT_ACTIONS_PORT}"


def owner_connection(settings: Mapping[str, str]) -> Connection:
    """The owner login (PG_USER), for reads the checks need across roles. Never used by the app."""
    from ct_actions.db import connect_owner

    return connect_owner(settings_for(settings))


def ct_web_connection(settings: Mapping[str, str]) -> Connection:
    """The application login (ct_app), which the BFF uses before it SET ROLE ct_web."""
    cfg = settings_for(settings)
    return psycopg.connect(
        host=cfg.pg_host,
        port=cfg.pg_port,
        dbname=cfg.pg_db,
        user=cfg.pg_app_user,
        password=cfg.pg_app_password,
        autocommit=False,
    )


def erp_session(settings: Mapping[str, str]) -> tuple[str, Any]:
    """(container, httpx client) for learner1 as the service user. The caller closes the client."""
    container = container_id()
    creds = credentials_of(settings)
    return container, erp_http(creds, container)


def encode_cursor(priority: str, po_id: str) -> str:
    """The opaque inbox cursor of the page after (priority, po_id), as ct_webapi encodes it."""
    raw = json.dumps({"p": priority, "o": po_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def nearest_rank(values: list[float], percent: float) -> float:
    """The nearest-rank percentile of `values` (the value at rank ceil(p * n))."""
    if not values:
        raise ValueError("no samples")
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100.0 * len(ordered)))
    return ordered[rank - 1]


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
