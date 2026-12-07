"""SharePoint connector: Microsoft Graph drive delta pages (Phase 1, task 1.5; mocked in tests).

The connector reads the delta feed of one drive. A page holds driveItem changes and either an
@odata.nextLink (more pages follow) or an @odata.deltaLink (the stream is caught up). Each item is
one envelope, keyed by its id and version (eTag). The ACL is the item's expanded permissions; an
item whose permissions cannot be read is dead-lettered, never stored with an empty list (rule 6).
Content is not downloaded here: the record carries the item metadata; file bytes come later through
the blob store.

Cursor: the next page URL while paging, then the delta link. Items before the last of a page carry
the page URL, so a crash mid-page repeats that page and de-duplication absorbs the repeat.
Live Graph calls are staging-only and behind a flag; Phase 1 tests run against a mock.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.rest_api import (
    Resolver,
    Transport,
    fetch,
    http_get,
    redact_url,
    system_resolve,
)
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "sharepoint"


def _principals(entry: dict[str, Any]) -> tuple[str, ...]:
    permissions = entry.get("permissions")
    if not isinstance(permissions, list):
        return ()
    found: list[str] = []
    for permission in permissions:
        if isinstance(permission, dict):
            principal = permission.get("principal")
            if isinstance(principal, str) and principal:
                found.append(principal)
    return tuple(found)


GRAPH_HOST = "graph.microsoft.com"


def _on_host(url: str, host: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname == host


class SharepointConnector:
    name = SOURCE

    def __init__(
        self,
        start_url: str,
        *,
        load_id: str,
        ingested_at: datetime,
        resolve: Resolver = system_resolve,
        transport: Transport = http_get,
        graph_host: str = GRAPH_HOST,
    ) -> None:
        self._start_url = start_url
        self._load_id = load_id
        self._ingested_at = ingested_at
        self._resolve = resolve
        self._transport = transport
        # Every page is fetched from this host only. A link in a page cannot send the connector
        # (and any token it later carries) to another server.
        self._graph_host = graph_host

    def discover(self) -> Iterable[str]:
        return [self._start_url]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        url = self._start_url if cursor is None else cursor
        while True:
            if not _on_host(url, self._graph_host):
                error = f"URL is not an https address on {self._graph_host}: refused"
                yield RecordError(source_uri=redact_url(url), error=error, cursor=url)
                return
            try:
                _, document = fetch(url, self._resolve, self._transport)
            except (ValueError, OSError) as exc:
                yield RecordError(source_uri=redact_url(url), error=str(exc), cursor=url)
                return
            if not isinstance(document, dict) or not isinstance(document.get("value"), list):
                yield RecordError(
                    source_uri=redact_url(url), error="page has no value list", cursor=url
                )
                return
            following = document.get("@odata.nextLink")
            delta = document.get("@odata.deltaLink")
            if isinstance(following, str):
                page_cursor = following
            elif isinstance(delta, str):
                page_cursor = delta
            else:
                error = "page has neither an @odata.nextLink nor an @odata.deltaLink"
                yield RecordError(source_uri=redact_url(url), error=error, cursor=url)
                return
            values: list[Any] = document["value"]
            for index, entry in enumerate(values):
                is_last = index == len(values) - 1
                yield self._item(entry, page_cursor if is_last else url, index)
            if not isinstance(following, str):
                return
            url = following

    def _item(self, entry: object, cursor: str, index: int) -> Item:
        if not isinstance(entry, dict):
            return RecordError(
                source_uri=f"sharepoint item {index}", error="item is not an object", cursor=cursor
            )
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not item_id:
            return RecordError(
                source_uri=f"sharepoint item {index}", error="item has no id", cursor=cursor
            )
        uri = f"sharepoint/{item_id}"
        if "@removed" in entry:
            # Deletions are recorded, never applied: stored versions are kept (ADR-11, append-only).
            return RecordError(
                source_uri=uri, error="removed at source; stored versions are kept", cursor=cursor
            )
        principals = _principals(entry)
        if not principals:
            error = "item has no readable permissions; the ACL cannot be kept"
            return RecordError(source_uri=uri, error=error, cursor=cursor)
        modified_text = entry.get("lastModifiedDateTime")
        try:
            modified = datetime.fromisoformat(str(modified_text))
        except ValueError:
            return RecordError(
                source_uri=uri,
                error=f"lastModifiedDateTime is not an ISO timestamp: {modified_text!r}",
                cursor=cursor,
            )
        if modified.tzinfo is None:
            return RecordError(
                source_uri=uri, error="lastModifiedDateTime has no timezone", cursor=cursor
            )
        etag = entry.get("eTag")
        canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"))
        return ReadResult(
            envelope=Envelope(
                source_system=SOURCE,
                source_uri=uri,
                content_hash=sha256_hex(canonical.encode("utf-8")),
                mime_type="application/json",
                ingested_at=self._ingested_at,
                load_id=self._load_id,
                source_version=etag
                if isinstance(etag, str) and etag.strip() == etag and etag
                else None,
                modified_at=modified,
                acl_principals=principals,
                payload=entry,
            ),
            cursor=cursor,
        )
