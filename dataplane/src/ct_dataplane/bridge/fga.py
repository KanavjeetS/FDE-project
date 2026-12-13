"""The org relation tuples of the bridged objects (Phase 2, task 2.17; spec sections 1.5 and 2.6).

For every bridged object except Organization the bridge keeps one tuple,
`(organization:<org>, org, <fga type>:<id>)`, equal to what `ont` says. `converge` writes the
missing tuples and deletes the extra ones. Nothing else: the bridge never touches a tuple whose
object is an organization (those belong to foundry_auth.py) or whose relation is not `org`.

OpenFGA 1.8.2 refuses a write chunk that holds one existing tuple, as a 400 with code
`write_failed_due_to_invalid_input` (the fork's tuple writer reads the same code, B24). Such a
chunk is written again one tuple at a time, and "already exists" counts as written.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterable, Iterator
from typing import Final

from ct_dataplane.bridge.client import (
    TRANSIENT_STATUSES,
    Response,
    RetriesExhausted,
    Transport,
    retry_delay,
)
from ct_dataplane.bridge.mapping import ORG_TUPLE_FGA_TYPES

TupleKey = tuple[str, str, str]  # (user, relation, object)
RELATION: Final[str] = "org"
CHUNK: Final[int] = 100  # OpenFGA's maximum tuples per write call (B24)
READ_PAGE: Final[int] = 100
WRITE_FAILED: Final[str] = "write_failed_due_to_invalid_input"
ALREADY_EXISTS: Final[str] = "already exist"
ALREADY_GONE: Final[str] = "does not exist"
TIMEOUT: Final[float] = 30.0


class FgaError(Exception):
    """OpenFGA refused a read or a write (exit 3). Carries the HTTP status and code only."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"OpenFGA refused the request (HTTP {status} {code})")
        self.status = status
        self.code = code


def _chunks(items: list[TupleKey]) -> Iterator[list[TupleKey]]:
    for start in range(0, len(items), CHUNK):
        yield items[start : start + CHUNK]


def _check(key: TupleKey) -> None:
    """A tuple outside the org relation of the 13 bridged types is a programming error."""
    user, relation, obj = key
    object_type, separator, _ = obj.partition(":")
    if not separator or not user.startswith("organization:"):
        raise AssertionError("the bridge only writes organization tuples")
    if relation != RELATION:
        raise AssertionError("the bridge only writes the org relation")
    if object_type not in ORG_TUPLE_FGA_TYPES:
        raise AssertionError("the bridge only writes tuples of the 13 org-scoped types")


def _error_code(response: Response) -> tuple[str, str]:
    """(code, message) of an OpenFGA error body. The message is read to match, never logged."""
    try:
        data = json.loads(response.body)
    except ValueError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    code = data.get("code")
    message = data.get("message")
    return (
        code if isinstance(code, str) else "",
        message if isinstance(message, str) else "",
    )


class OrgTupleSync:
    def __init__(
        self,
        openfga_url: str,
        store_id: str,
        transport: Transport,
        *,
        rng: random.Random,
        sleep: Callable[[float], object],
        attempts: int = 6,
        base: float = 0.5,
        cap: float = 8.0,
    ) -> None:
        self._store_url = f"{openfga_url.rstrip('/')}/stores/{store_id}"
        self._transport = transport
        self._rng = rng
        self._sleep = sleep
        self._attempts = attempts
        self._base = base
        self._cap = cap

    def existing(self, orgs: Iterable[str], fga_types: Iterable[str]) -> set[TupleKey]:
        """Every org tuple held in OpenFGA for these organizations and object types."""
        types = list(fga_types)
        found: set[TupleKey] = set()
        for fga_type in types:
            if fga_type not in ORG_TUPLE_FGA_TYPES:
                raise AssertionError("the bridge only reads the 13 org-scoped types")
        for org in orgs:
            for fga_type in types:
                found |= self._read_all(org, fga_type)
        return found

    def converge(self, desired: set[TupleKey], existing: set[TupleKey]) -> tuple[int, int]:
        """Writes the missing tuples and deletes the extra ones. Returns (written, deleted)."""
        for key in desired | existing:
            _check(key)
        to_write = sorted(desired - existing)
        to_delete = sorted(existing - desired)
        written = sum(self._write(chunk, delete=False) for chunk in _chunks(to_write))
        deleted = sum(self._write(chunk, delete=True) for chunk in _chunks(to_delete))
        return written, deleted

    def _read_all(self, org: str, fga_type: str) -> set[TupleKey]:
        found: set[TupleKey] = set()
        token = ""
        while True:
            body: dict[str, object] = {
                "tuple_key": {
                    "user": f"organization:{org}",
                    "relation": RELATION,
                    "object": f"{fga_type}:",
                },
                "page_size": READ_PAGE,
            }
            if token:
                body["continuation_token"] = token
            response = self._send(f"{self._store_url}/read", body)
            if response.status != 200:
                code, _ = _error_code(response)
                raise FgaError(response.status, code or "UNPARSEABLE")
            try:
                data = json.loads(response.body)
                for item in data.get("tuples", []):
                    key = item["key"]
                    found.add((str(key["user"]), str(key["relation"]), str(key["object"])))
                token = str(data.get("continuation_token") or "")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise FgaError(response.status, "UNPARSEABLE") from None
            if not token:
                return found

    def _write(self, keys: list[TupleKey], *, delete: bool) -> int:
        """One write (or delete) call. Returns how many of `keys` now hold their desired state."""
        if not keys:
            return 0
        response = self._write_call(keys, delete=delete)
        if response.status == 200:
            return len(keys)
        code, _ = _error_code(response)
        if response.status == 400 and code == WRITE_FAILED:
            return sum(self._write_one(key, delete=delete) for key in keys)
        raise FgaError(response.status, code or "UNPARSEABLE")

    def _write_one(self, key: TupleKey, *, delete: bool) -> int:
        response = self._write_call([key], delete=delete)
        if response.status == 200:
            return 1
        code, message = _error_code(response)
        marker = ALREADY_GONE if delete else ALREADY_EXISTS
        if response.status == 400 and code == WRITE_FAILED and marker in message:
            return 1  # already in the desired state
        raise FgaError(response.status, code or "UNPARSEABLE")

    def _write_call(self, keys: list[TupleKey], *, delete: bool) -> Response:
        section = {"tuple_keys": [{"user": u, "relation": r, "object": o} for u, r, o in keys]}
        body: dict[str, object] = {"deletes": section} if delete else {"writes": section}
        return self._send(f"{self._store_url}/write", body)

    def _send(self, url: str, body: dict[str, object]) -> Response:
        """POST with the section 2.5 retries for transient failures. Other answers are returned."""
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        failures = 0
        while True:
            try:
                response: Response | None = self._transport.request(
                    "POST",
                    url,
                    {"Content-Type": "application/json", "Accept": "application/json"},
                    payload,
                    TIMEOUT,
                )
            except OSError:
                response = None
            if response is not None and response.status not in TRANSIENT_STATUSES | {429, 500}:
                return response
            failures += 1
            if failures >= self._attempts:
                raise RetriesExhausted(failures, None if response is None else response.status)
            delay = retry_delay(
                None if response is None else response.status,
                None if response is None else response.headers.get("retry-after"),
                failures,
                base=self._base,
                cap=self._cap,
                rng=self._rng,
            )
            self._sleep(delay)
