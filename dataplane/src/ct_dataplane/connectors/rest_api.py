"""Generic REST connector with an SSRF guard (Phase 1, task 1.5; docs/CONNECTORS.md rule 7).

The connector follows "next" links from a start URL. Each page is one envelope, keyed by its URL.
The cursor is the URL of the next page, and DONE once the last page is read, so a rerun never
re-reads a finished stream (rule 1). Before every request, including every page after the first,
the guard resolves the host and refuses any URL that reaches a private, loopback, link-local,
multicast, reserved or unspecified address. Redirects are refused, so a public URL cannot bounce
the request to an internal one. The guard resolves names before connecting, so a DNS answer that
changes between the check and the connect (DNS rebinding) is not caught here; the egress policy
of the deployment is the second layer, recorded in docs/CONNECTORS.md.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from urllib.parse import urlsplit

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "rest_api"
DONE = "done"
MAX_BYTES = 5_000_000
TIMEOUT_SECONDS = 10

Resolver = Callable[[str], list[str]]
Transport = Callable[[str], bytes]


class BlockedUrlError(ValueError):
    """A URL the SSRF guard refuses."""


def system_resolve(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def _is_private(address: str) -> bool:
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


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
        raise BlockedUrlError(f"redirect to {newurl} refused: every URL must pass the guard")


def http_get(url: str) -> bytes:
    """One GET with a timeout and a size cap. Callers guard the URL first."""
    opener = urllib.request.build_opener(_NoRedirect)
    # The URL has passed guard_url by the time this runs; the scheme is checked there.
    with opener.open(url, timeout=TIMEOUT_SECONDS) as response:
        body: bytes = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"response is larger than {MAX_BYTES} bytes")
    return body


def fetch(url: str, resolve: Resolver, transport: Transport) -> tuple[bytes, object]:
    """Guarded GET of one JSON document.

    Raises ValueError for a blocked URL or a body that is not JSON, and OSError for a transport
    failure.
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
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._start_url = start_url
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at
        self._resolve = resolve
        self._transport = transport

    def discover(self) -> Iterable[str]:
        return [self._start_url]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        url = self._start_url if cursor is None else cursor
        if url == DONE:
            return
        while True:
            item = self._page(url)
            yield item
            if isinstance(item, RecordError) or item.cursor == DONE:
                return
            url = item.cursor

    def _page(self, url: str) -> Item:
        try:
            body, page = fetch(url, self._resolve, self._transport)
        except (ValueError, OSError) as exc:
            return RecordError(source_uri=url, error=str(exc), cursor=url)
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            return RecordError(source_uri=url, error="page has no items list", cursor=url)
        following = page.get("next")
        if following is not None and not isinstance(following, str):
            return RecordError(source_uri=url, error="next is not a URL", cursor=url)
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=url,
            content_hash=sha256_hex(body),
            mime_type="application/json",
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            acl_principals=self._acl,
            payload=page,
        )
        return ReadResult(envelope=envelope, cursor=following or DONE)
