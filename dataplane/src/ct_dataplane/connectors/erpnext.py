"""ERPNext connector: records from the ERPNext v16 REST resource list (Phase 1, task 1.5).

Reads a document list shaped like ERPNext's API response ({"data": [...]}), watermarked on
"modified". Each record is one version of one document, keyed by its name. The list must be a
JSON object with a data array of objects; anything else is dead-lettered as a whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from ct_dataplane.connector import Item, RecordError
from ct_dataplane.connectors.filemarks import read_regular_file
from ct_dataplane.connectors.watermark import row_items

SOURCE = "erpnext"


class ErpnextConnector:
    name = SOURCE

    def __init__(
        self,
        resource: Path,
        *,
        doctype: str,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._resource = resource
        self._doctype = doctype
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [self._resource.name]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = cursor or ""
        try:
            document: object = json.loads(read_regular_file(self._resource).decode("utf-8"))
        except OSError as exc:  # unreadable, or refused by read_regular_file
            yield RecordError(
                source_uri=self._resource.name,
                error=f"could not read file: {type(exc).__name__}: {exc}",
                cursor=after,
            )
            return
        except ValueError as exc:
            yield RecordError(
                source_uri=self._resource.name, error=f"invalid JSON: {exc}", cursor=after
            )
            return
        data = document.get("data") if isinstance(document, dict) else None
        if not isinstance(data, list) or not all(isinstance(record, dict) for record in data):
            error = "no data list of records"
            yield RecordError(source_uri=self._resource.name, error=error, cursor=after)
            return
        yield from row_items(
            data,
            source=SOURCE,
            table=self._doctype,
            primary_key="name",
            watermark="modified",
            after=after,
            acl_principals=self._acl,
            load_id=self._load_id,
            ingested_at=self._ingested_at,
        )
