---
name: connector-authoring
description: How to add a data-plane connector (SharePoint, S3, databases, files, Excel/CSV, PDF/images, event logs, GLEIF, REST). Use for anything under dataplane/connectors.
---
# Connector contract

1. Implement `discover()`, `read_incremental(cursor) -> Iterator[Envelope]`, `checkpoint(cursor)`.
2. Emit only `dataplane.envelope.Envelope`: source_system, source_uri, source_version, content_hash (sha256 of normalised bytes), mime_type, modified_at, acl_principals, payload or blob_ref, load_id.
3. Incremental only: SharePoint via Graph driveItem delta token; S3 via events (listing as backfill); databases via CDC or `updated_at` watermark; files via mtime+hash.
4. Permissions travel with data: always fill `acl_principals`; never drop a record for missing ACLs — send it to the dead-letter table.
5. Tables (Excel/CSV/DB) land as typed tables with column profiles; documents go through Docling and keep layout JSON.
6. Retries with exponential backoff; respect 429 Retry-After; no secrets in logs; block private-network URLs in REST/webhook connectors (SSRF).
7. Tests: a fixture per format in tests/fixtures; a re-run must ingest zero new rows; a changed file ingests exactly one new version.
