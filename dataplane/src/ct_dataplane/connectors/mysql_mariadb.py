"""MySQL / MariaDB connector: a CSV export of a legacy table (Phase 1, task 1.5; DESIGN section 11).

Reads the export with a watermark column (for example created_at). Each row is one version of one
row, keyed by its primary key. A legacy table with no updated_at cannot show an update that leaves
the watermark unchanged; that limit is recorded in docs/CONNECTORS.md, not hidden. A malformed
export is dead-lettered as a whole.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from ct_dataplane.connector import Item, RecordError
from ct_dataplane.connectors.filemarks import read_regular_file
from ct_dataplane.connectors.tabular import parse_csv
from ct_dataplane.connectors.watermark import row_items

SOURCE = "mysql_mariadb"


class MysqlMariadbConnector:
    name = SOURCE

    def __init__(
        self,
        export: Path,
        *,
        table: str,
        primary_key: str,
        watermark: str,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._export = export
        self._table = table
        self._primary_key = primary_key
        self._watermark = watermark
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [self._export.name]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = cursor or ""
        try:
            _, rows = parse_csv(read_regular_file(self._export))
        except OSError as exc:  # unreadable, or refused by read_regular_file
            yield RecordError(
                source_uri=self._export.name,
                error=f"could not read file: {type(exc).__name__}: {exc}",
                cursor=after,
            )
            return
        except (ValueError, csv.Error) as exc:
            yield RecordError(source_uri=self._export.name, error=str(exc), cursor=after)
            return
        yield from row_items(
            rows,
            source=SOURCE,
            table=self._table,
            primary_key=self._primary_key,
            watermark=self._watermark,
            after=after,
            acl_principals=self._acl,
            load_id=self._load_id,
            ingested_at=self._ingested_at,
        )
