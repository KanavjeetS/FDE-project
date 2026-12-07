"""Envelope sink for Postgres (Phase 1, task 1.8; migration 0002).

One envelope is written by one statement: the content row (stg.content, one per hash), the source
version (raw.manifest, UNIQUE per location and hash) and its ACL rows (raw.manifest_acl). A single
statement is atomic even in autocommit mode, so a crash can never leave a version without its ACL.

accept() returns True only when a new manifest row was written. A re-run that sees the same content
at the same location therefore reports nothing new, and a changed file reports exactly one new
version. The content row is shared by every location that carries the same bytes.
"""

from __future__ import annotations

import json

from ct_dataplane.cursor import SqlExecutor
from ct_dataplane.envelope import Envelope

ACCEPT_SQL = """
WITH content AS (
    INSERT INTO stg.content (content_hash, mime_type, first_load_id)
    VALUES (%s, %s, %s)
    ON CONFLICT (content_hash) DO NOTHING
), manifest AS (
    INSERT INTO raw.manifest (
        source_system, source_uri, content_hash, mime_type, source_version,
        modified_at, ingested_at, load_id, payload, blob_ref
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
    ON CONFLICT (source_system, source_uri, content_hash) DO NOTHING
    RETURNING manifest_id
)
INSERT INTO raw.manifest_acl (manifest_id, principal)
SELECT manifest.manifest_id, principal.value
FROM manifest CROSS JOIN unnest(%s::text[]) AS principal (value)
RETURNING manifest_id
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
                envelope.content_hash,
                envelope.mime_type,
                envelope.load_id,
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
        return bool(rows)
