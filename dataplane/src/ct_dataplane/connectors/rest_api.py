"""Generic REST connector with an SSRF guard (Phase 1, task 1.5; docs/CONNECTORS.md rules 6 and 7).

The connector follows "next" links from a start URL. Each page is one envelope, keyed by its
redacted URL. The cursor is the URL of the next page, and DONE once the last page is read; DONE
means caught up, so the next run starts again at the first page and the sink skips what it already
holds (ADR-13 item 3). A next link must stay on the start URL's scheme, host and port, must not
repeat a page already read in the run, and a run reads at most max_pages pages (ADR-14).

Before every request, including every page after the first, the guard resolves the host and
refuses any URL that reaches a private, loopback, link-local, multicast, reserved, unspecified or
IPv4-embedding (NAT64, 6to4, IPv4-compatible) address. Redirects are refused, so a public URL
cannot bounce the request to an internal one. The guard resolves names before connecting, so a DNS
answer that changes between the check and the connect (DNS rebinding) is not caught here; the
egress policy of the deployment is the second layer, recorded in docs/CONNECTORS.md.

A page that fails with HTTP 429 or 503 is retried after the server's Retry-After, capped at 60
seconds. Other transport failures are retried with jittered backoff. After the last attempt the
page is dead-lettered with its URL. A blocked URL and invalid JSON are never retried.
"""

from __future__ import annotations

import ipaddress
import json
import random
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.envelope import Envelope, sha256_hex
from ct_dataplane.redact import SENSITIVE_PARAMETERS, redact_text, redact_url
from ct_dataplane.retry import backoff_delay

__all__ = ["SENSITIVE_PARAMETERS", "RestApiConnector", "fetch", "guard_url", "redact_url"]

SOURCE = "rest_api"
DONE = "done"
MAX_BYTES = 5_000_000
MAX_PAGES = 10_000
TIMEOUT_SECONDS = 10
ATTEMPTS = 3
BASE_SECONDS = 1.0
CAP_SECONDS = 30.0
RETRY_AFTER_CAP_SECONDS = 60.0
RETRYABLE_STATUS = (429, 503)

Resolver = Callable[[str], list[str]]
Transport = Callable[[str], bytes]


class BlockedUrlError(ValueError):
    """A URL the SSRF guard refuses."""


class RetryableHttpError(OSError):
    """HTTP 429 or 503: the server asks the client to come back later."""

    def __init__(self, status: int, retry_after: float | None) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.retry_after = retry_after


def system_resolve(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait for a Retry-After header: a number of seconds, or an HTTP date.

    Returns None when the header is missing or cannot be read, so the caller falls back to backoff.
    A date in the past means wait 0 seconds.
    """
    if value is None:
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - now).total_seconds())


# IPv6 ranges that carry an IPv4 address inside them. A NAT64 gateway or a 6to4 relay would turn
# them into a connection to that IPv4 address, which may be private, so they are refused outright.
_IPV4_EMBEDDING = (
    ipaddress.IPv6Network("64:ff9b::/96"),  # NAT64, well-known prefix
    ipaddress.IPv6Network("64:ff9b:1::/48"),  # NAT64, local use
    ipaddress.IPv6Network("::/96"),  # IPv4-compatible (deprecated)
    ipaddress.IPv6Network("2002::/16"),  # 6to4
)


def _is_private(address: str) -> bool:
    """True for every address that is not public. is_global also covers shared address space
    (100.64.0.0/10, which holds cloud metadata services) and the other reserved blocks."""
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in _IPV4_EMBEDDING):
            return True
    return not ip.is_global or ip.is_multicast


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int | None] | None:
    """(scheme, host, port) of a URL, or None when it cannot be read. The default port and a
    trailing dot on the host are normalised, so https://h/ and https://h.:443/ are one origin."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    return scheme, parts.hostname.lower().rstrip("."), port or _DEFAULT_PORTS.get(scheme)


def _digest(url: str) -> str:
    return sha256_hex(url.encode("utf-8"))


def _location(url: str) -> str:
    """The redacted URL, as the page's source_uri. When redaction changed the URL, a short hash of
    the real URL is added, so two pages that differ only in a redacted value (a page token, say)
    stay two locations. The hash cannot be turned back into the value."""
    shown = redact_url(url)
    if shown == url or shown == "<unreadable URL>":
        return shown
    return f"{shown}#url-sha256={_digest(url)[:16]}"


def _is_transient(error: OSError) -> bool:
    """Worth another attempt: rate limits, server errors and network failures. A 401 or 404 is a
    permanent answer, so it is dead-lettered at once rather than retried."""
    if isinstance(error, RetryableHttpError):
        return True
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= 500
    return True


def guard_url(url: str, resolve: Resolver = system_resolve) -> None:
    """Raise BlockedUrlError unless url is http(s) and every address its host resolves to is
    public."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedUrlError(f"scheme {parts.scheme!r} is not allowed")
    if not parts.hostname:
        raise BlockedUrlError("URL has no host")
    for address in resolve(parts.hostname):
        if _is_private(address):
            raise BlockedUrlError(
                f"{parts.hostname} resolves to {address}, a private or reserved address"
            )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise BlockedUrlError(
            f"redirect to {redact_url(newurl)} refused: every URL must pass the guard"
        )


def http_get(url: str) -> bytes:
    """One GET with a timeout and a size cap. Callers guard the URL first.

    HTTP 429 and 503 raise RetryableHttpError with the parsed Retry-After. Other HTTP errors raise
    as they are.
    """
    # No proxy: an environment proxy would connect to a host the guard never checked.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    # The URL has passed guard_url by the time this runs; the scheme is checked there.
    try:
        with opener.open(url, timeout=TIMEOUT_SECONDS) as response:
            body: bytes = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in RETRYABLE_STATUS:
            retry_after = parse_retry_after(exc.headers.get("Retry-After"), datetime.now(UTC))
            raise RetryableHttpError(exc.code, retry_after) from exc
        raise
    if len(body) > MAX_BYTES:
        raise ValueError(f"response is larger than {MAX_BYTES} bytes")
    return body


def fetch(url: str, resolve: Resolver, transport: Transport) -> tuple[bytes, object]:
    """Guarded GET of one JSON document.

    Raises ValueError for a blocked URL or a body that is not JSON, and OSError for a transport
    failure (RetryableHttpError is one of those).
    """
    guard_url(url, resolve)
    body = transport(url)
    try:
        document: object = json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    return body, document


class RestApiConnector:
    name = SOURCE

    def __init__(
        self,
        start_url: str,
        *,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
        resolve: Resolver = system_resolve,
        transport: Transport = http_get,
        attempts: int = ATTEMPTS,
        base: float = BASE_SECONDS,
        cap: float = CAP_SECONDS,
        rng: random.Random | None = None,
        sleep: Callable[[float], object] = time.sleep,
        max_pages: int = MAX_PAGES,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        self._start_url = start_url
        self._start_origin = _origin(start_url)
        self._max_pages = max_pages
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at
        self._resolve = resolve
        self._transport = transport
        self._attempts = attempts
        self._base = base
        self._cap = cap
        # Seeded, so a rerun waits the same way (rule 5). The jitter is not security-sensitive.
        self._rng = rng if rng is not None else random.Random(0)  # noqa: S311 - seeded jitter
        self._sleep = sleep

    def discover(self) -> Iterable[str]:
        return [self._start_url]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        # DONE means caught up, not finished for good: the next run starts again at the first page,
        # so items added to the API later are read. The sink skips what is already stored. A saved
        # cursor on another origin (written before the origin pin) is not followed either.
        resume = cursor not in (None, DONE) and _origin(str(cursor)) == self._start_origin
        url = str(cursor) if resume else self._start_url
        seen: set[str] = set()  # sha256 of each URL read, so a long link costs 64 bytes here
        while True:
            seen.add(_digest(url))
            item = self._page(url)
            if isinstance(item, RecordError):
                yield item
                return
            following = item.cursor
            problem = self._next_problem(following, seen)
            if problem is not None:
                # Keep the page, end the stream at it, and say why. The next run starts over.
                yield ReadResult(envelope=item.envelope, cursor=DONE)
                yield RecordError(source_uri=redact_url(following), error=problem, cursor=DONE)
                return
            yield item
            if following == DONE or len(seen) >= self._max_pages:
                # Past the page cap the cursor already points at the next page: the next run
                # resumes there.
                return
            url = following

    def _next_problem(self, following: str, seen: set[str]) -> str | None:
        if following == DONE:
            return None
        if _origin(following) != self._start_origin:
            return "next link leaves the start URL's scheme, host or port; not followed"
        if _digest(following) in seen:
            return "next link repeats a page already read in this run; stream stopped"
        return None

    def _fetch(self, url: str) -> tuple[bytes, object]:
        for attempt in range(self._attempts - 1):
            try:
                return fetch(url, self._resolve, self._transport)
            except OSError as exc:
                if not _is_transient(exc):
                    raise
                self._sleep(self._wait(attempt, exc))
        # The last attempt runs outside the try, so its error reaches _page.
        return fetch(url, self._resolve, self._transport)

    def _wait(self, attempt: int, error: OSError) -> float:
        if isinstance(error, RetryableHttpError) and error.retry_after is not None:
            return min(error.retry_after, RETRY_AFTER_CAP_SECONDS)
        return backoff_delay(attempt, base=self._base, cap=self._cap, rng=self._rng)

    def _page(self, url: str) -> Item:
        shown = _location(url)
        try:
            body, page = self._fetch(url)
        except Exception as exc:  # any failure of one page (HTTP, decode, nesting) is dead-lettered
            return RecordError(source_uri=shown, error=redact_text(str(exc)), cursor=url)
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            return RecordError(source_uri=shown, error="page has no items list", cursor=url)
        following = page.get("next")
        if following is not None and not isinstance(following, str):
            return RecordError(source_uri=shown, error="next is not a URL", cursor=url)
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=shown,
            content_hash=sha256_hex(body),
            mime_type="application/json",
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            acl_principals=self._acl,
            payload=page,
        )
        return ReadResult(envelope=envelope, cursor=following or DONE)
