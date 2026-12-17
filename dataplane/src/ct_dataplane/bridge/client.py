"""HTTP for the bridge (Phase 2, task 2.17; spec section 2.5). Stdlib only: urllib.

- `TokenSource`: a client-credentials token, cached, refreshed when under 60 s remain.
- `BulkClient.post`: one batch to POST /api/v1/bulk/upsert, with the retry table of section 2.5.
- `urllib_transport`: the one real `Transport`; tests inject fakes with the same signature.

Nothing here logs or prints. Exception messages carry an HTTP status and an error code only: never
the client secret, a token, a response body, a property value or a key.
"""

from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Protocol

from ct_dataplane.bridge.batcher import Batch
from ct_dataplane.retry import backoff_delay

TOKEN_REFRESH_MARGIN: Final[float] = 60.0
BULK_PATH: Final[str] = "/api/v1/bulk/upsert"
BULK_TIMEOUT: Final[float] = 65.0  # the route's statement and transaction limits are 30 s and 60 s
RETRY_AFTER_CAP: Final[float] = 30.0
TRANSIENT_STATUSES: Final[frozenset[int]] = frozenset({502, 503, 504})
MAX_ISSUES: Final[int] = 20


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]  # names in lower case
    body: bytes


class Transport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response: ...


class UrllibTransport:
    """The production Transport: urllib, over one exchange per call."""

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        return urllib_transport(method, url, headers, body, timeout)


def urllib_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> Response:
    """One HTTP exchange. A non-2xx answer is returned, not raised. Connection errors and socket
    timeouts (OSError) propagate; the callers retry them."""
    # The URL comes from configuration (http or https only), never from a response.
    if not url.startswith(("http://", "https://")):
        raise ValueError("the bridge talks to http or https URLs only")
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310
            return Response(reply.status, _lower(reply.headers.items()), reply.read())
    except urllib.error.HTTPError as error:
        return Response(error.code, _lower(error.headers.items()), error.read())


def _lower(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    return {name.lower(): value for name, value in pairs}


class AuthFailure(Exception):
    """The token endpoint or the bulk route refused the bridge's credentials (exit 5)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"authentication refused (HTTP {status})")
        self.status = status


class ConfigError(Exception):
    """The bulk route is not mounted (404): BULK_UPSERT_* is unset in the gateway (exit 2)."""


class RetriesExhausted(Exception):
    """Every attempt failed with a transient error (exit 3)."""

    def __init__(self, attempts: int, status: int | None) -> None:
        super().__init__(f"gave up after {attempts} attempts (last HTTP status {status})")
        self.attempts = attempts
        self.status = status


class BadResponse(Exception):
    """A 200 answer that does not have the documented shape (exit 3)."""


class BatchRefused(Exception):
    """The route refused the batch and wrote nothing (400, 409, 413). Not retried (B12)."""

    retryable = False

    def __init__(
        self,
        status: int,
        code: str,
        issues: tuple[tuple[int, str, str | None], ...] = (),
    ) -> None:
        super().__init__(f"batch refused: HTTP {status} {code}")
        self.status = status
        self.code = code
        self.issues = issues


@dataclass(frozen=True)
class Counts:
    created: int
    updated: int
    unchanged: int
    deleted: int = 0  # task 3.16: the route's deleted (objects and links)
    replaced: int = 0  # links only: a re-target that replaced the old link
    cascaded: int = 0  # links only: links removed with a deleted object


@dataclass(frozen=True)
class BatchResult:
    objects: Counts
    links: Counts
    tuples_minted: int
    tuples_failed: int
    attempts: int


def retry_delay(
    status: int | None,
    retry_after: str | None,
    failures: int,
    *,
    base: float,
    cap: float,
    rng: random.Random,
) -> float:
    """Seconds to wait after the `failures`-th transient failure (1-based), per section 2.5."""
    backoff = backoff_delay(failures - 1, base=base, cap=cap, rng=rng)
    if status == 429:
        try:
            advised = float(retry_after or 0.0)
        except ValueError:
            advised = 0.0
        return min(RETRY_AFTER_CAP, max(advised, backoff))
    return backoff


def _error_of(response: Response) -> tuple[str, bool, tuple[tuple[int, str, str | None], ...]]:
    """(code, retryable, issues) of an error envelope. The body is parsed, never echoed."""
    try:
        error = json.loads(response.body).get("error", {})
    except (ValueError, AttributeError):
        return "UNPARSEABLE", False, ()
    if not isinstance(error, dict):
        return "UNPARSEABLE", False, ()
    code = error.get("code")
    issues: list[tuple[int, str, str | None]] = []
    details = error.get("details")
    listed = details.get("errors", []) if isinstance(details, dict) else []
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict):
            continue
        index, item_code, field = item.get("index"), item.get("code"), item.get("field")
        if isinstance(index, int) and isinstance(item_code, str):
            issues.append((index, item_code, field if isinstance(field, str) else None))
    return (
        code if isinstance(code, str) else "UNPARSEABLE",
        error.get("retryable") is True,
        tuple(issues[:MAX_ISSUES]),
    )


class TokenSource:
    """The bridge's access token from Keycloak, by the client-credentials grant."""

    def __init__(
        self,
        token_url: str,
        client_id: str,
        client_secret: str,
        transport: Transport,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._transport = transport
        self._clock: Callable[[], float] = clock or time.monotonic
        self._token: str | None = None
        self._expires_at = 0.0

    def get(self) -> str:
        if self._token is not None and self._clock() < self._expires_at - TOKEN_REFRESH_MARGIN:
            return self._token
        return self._fetch()

    def invalidate(self) -> None:
        self._token = None

    def _fetch(self) -> str:
        form = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        )
        response = self._transport.request(
            "POST",
            self._url,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            form.encode("utf-8"),
            BULK_TIMEOUT,
        )
        if response.status != 200:
            raise AuthFailure(response.status)
        try:
            data = json.loads(response.body)
        except ValueError:
            raise AuthFailure(response.status) from None
        token = data.get("access_token") if isinstance(data, dict) else None
        lifetime = data.get("expires_in") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token or not isinstance(lifetime, int | float):
            raise AuthFailure(response.status)
        self._token = token
        self._expires_at = self._clock() + float(lifetime)
        return token


class BulkClient:
    """POST /api/v1/bulk/upsert with the bridge's token and the section 2.5 retry table."""

    def __init__(
        self,
        api_base: str,
        tokens: TokenSource,
        transport: Transport,
        *,
        attempts: int = 6,
        base: float = 0.5,
        cap: float = 8.0,
        rng: random.Random,
        sleep: Callable[[float], object],
        timeout: float = BULK_TIMEOUT,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        self._url = api_base.rstrip("/") + BULK_PATH
        self._tokens = tokens
        self._transport = transport
        self._attempts = attempts
        self._base = base
        self._cap = cap
        self._rng = rng
        self._sleep = sleep
        self._timeout = timeout

    def post(self, batch: Batch) -> BatchResult:
        requests = 0
        failures = 0
        reauthenticated = False
        while True:
            requests += 1
            headers = {
                "Authorization": f"Bearer {self._tokens.get()}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            try:
                response: Response | None = self._transport.request(
                    "POST", self._url, headers, batch.body, self._timeout
                )
            except OSError:
                response = None  # connection refused, reset, or a socket timeout: transient

            if response is not None:
                if response.status == 200:
                    return _parse_result(response, requests)
                if response.status == 401:
                    if reauthenticated:
                        raise AuthFailure(401)
                    reauthenticated = True
                    self._tokens.invalidate()
                    continue
                if response.status == 403:
                    raise AuthFailure(403)
                if response.status == 404:
                    raise ConfigError("the bulk route is not mounted (HTTP 404)")
                code, retryable, issues = _error_of(response)
                transient = (
                    response.status == 429
                    or response.status in TRANSIENT_STATUSES
                    or (response.status == 500 and retryable)
                )
                if not transient:
                    raise BatchRefused(response.status, code, issues)
                status: int | None = response.status
                retry_after = response.headers.get("retry-after")
            else:
                status, retry_after = None, None

            failures += 1
            if failures >= self._attempts:
                raise RetriesExhausted(requests, status)
            self._sleep(
                retry_delay(
                    status,
                    retry_after,
                    failures,
                    base=self._base,
                    cap=self._cap,
                    rng=self._rng,
                )
            )


def _counts(section: Mapping[str, object]) -> Counts:
    """One section of the 200 answer. The keys added by patch 4b are absent in older answers: 0."""
    return Counts(
        int(str(section["created"])),
        int(str(section["updated"])),
        int(str(section["unchanged"])),
        deleted=int(str(section.get("deleted", 0))),
        replaced=int(str(section.get("replaced", 0))),
        cascaded=int(str(section.get("cascaded", 0))),
    )


def _parse_result(response: Response, attempts: int) -> BatchResult:
    try:
        data = json.loads(response.body)["data"]
        objects, links = data["objects"], data["links"]
        tuples = data.get("tuples", {})
        return BatchResult(
            objects=_counts(objects),
            links=_counts(links),
            tuples_minted=int(tuples.get("minted", 0)),
            tuples_failed=int(tuples.get("failed", 0)),
            attempts=attempts,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise BadResponse("the bulk route answered 200 without the documented counts") from None
