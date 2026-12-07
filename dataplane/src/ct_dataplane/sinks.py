"""Envelope sink for Postgres (Phase 1, task 1.8; migrations 0002 and 0003; ADR-11, ADR-12).

One envelope is written by one database call, raw.accept_version: the content row (stg.content,
one per hash), the version (raw.manifest, UNIQUE per location and hash), its snapshot of permissions
(raw.manifest_acl) and the location's current permissions (raw.location_acl), with an audit row
for each grant or revocation. The call is one statement, so a crash cannot leave a version without
its permissions or the permissions half applied.

accept() returns True only when a new version was written. A re-run that sees the same content at
the same location reports nothing new, and a changed file reports exactly one new version. The
content row is shared by every location that carries the same bytes.

The location's permissions follow every envelope that is not older than the ones held, so a
known version still brings in a revocation or a grant at its source. The sink runs as the ingest
role (SET ROLE ct_ingest), so the database grants and row-level policies apply to it.
"""

from __future__ import annotations

import json

from ct_dataplane.cursor import SqlExecutor
from ct_dataplane.envelope import Envelope

ACCEPT_SQL = """
SELECT raw.accept_version(
    %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::text[]
)
"""


class SqlEnvelopeSink:
    def __init__(self, db: SqlExecutor) -> None:
        self._db = db

    def accept(self, envelope: Envelope) -> bool:
        if not envelope.acl_principals:
            raise ValueError("an envelope without an ACL is never stored")
        payload = (
            json.dumps(dict(envelope.payload), sort_keys=True)
            if envelope.payload is not None
            else None
        )
        rows = self._db.execute(
            ACCEPT_SQL,
            (
                envelope.source_system,
                envelope.source_uri,
                envelope.content_hash,
                envelope.mime_type,
                envelope.source_version,
                envelope.modified_at,
                envelope.ingested_at,
                envelope.load_id,
                payload,
                envelope.blob_ref,
                list(envelope.acl_principals),
            ),
        )
        return bool(rows[0][0])
