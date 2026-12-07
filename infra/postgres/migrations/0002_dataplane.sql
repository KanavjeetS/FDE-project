-- Phase 1, task 1.2: the data-plane tables (DESIGN section 5, BUILD_PLAN Phase 1).
-- Applied by `make db-migrate` after every `make up`. Idempotent: safe to run again.
--
-- raw.manifest      one row per source version (location + content hash); a re-run that sees the
--                   same content at the same location adds nothing (UNIQUE).
-- raw.manifest_acl  the principals a version was ingested under: a snapshot, not access control.
--                   Access is per location (ADR-12): raw.location_acl, added in 0003, decides.
-- stg.content       one row per distinct content hash (exact de-duplication links locations to it).
-- ops.cursor        the resume point of each connector stream.
-- ops.dead_letter   records a connector could not process after its retries.

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS raw.manifest (
    manifest_id    bigserial PRIMARY KEY,
    source_system  text NOT NULL CHECK (source_system ~ '^[a-z][a-z0-9_]*$'),
    source_uri     text NOT NULL CHECK (source_uri <> '' AND btrim(source_uri) = source_uri),
    content_hash   text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    mime_type      text NOT NULL CHECK (mime_type ~ '^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$'),
    source_version text CHECK (source_version IS NULL OR source_version <> ''),
    modified_at    timestamptz,
    ingested_at    timestamptz NOT NULL,
    load_id        text NOT NULL CHECK (load_id <> ''),
    licence        text NOT NULL DEFAULT 'unknown',
    payload        jsonb,
    blob_ref       text CHECK (blob_ref IS NULL OR blob_ref <> ''),
    CHECK ((payload IS NULL) <> (blob_ref IS NULL)),
    UNIQUE (source_system, source_uri, content_hash)
);

CREATE TABLE IF NOT EXISTS raw.manifest_acl (
    manifest_id bigint NOT NULL REFERENCES raw.manifest (manifest_id) ON DELETE CASCADE,
    principal   text NOT NULL CHECK (principal <> ''),
    PRIMARY KEY (manifest_id, principal)
);

CREATE TABLE IF NOT EXISTS stg.content (
    content_hash  text PRIMARY KEY CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    mime_type     text NOT NULL,
    first_load_id text NOT NULL,
    first_seen_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.cursor (
    connector    text NOT NULL,
    stream       text NOT NULL,
    cursor_value text NOT NULL,
    load_id      text NOT NULL,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (connector, stream)
);

CREATE TABLE IF NOT EXISTS ops.dead_letter (
    dead_letter_id bigserial PRIMARY KEY,
    connector      text NOT NULL,
    source_uri     text NOT NULL,
    load_id        text NOT NULL,
    attempts       integer NOT NULL CHECK (attempts >= 1),
    error          text NOT NULL,
    failed_at      timestamptz NOT NULL DEFAULT now()
);
