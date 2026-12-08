-- Phase 1, task 1.9: fixes from the code and security reviews (ADR-14).
-- Applied by `make db-migrate` after 0003. Idempotent: safe to run again. `make db-migrate` re-runs
-- every file in order, so this file is the last word on what 0002 and 0003 set up.
--
-- 1. A file that changes A -> B -> A keeps three versions. The location + hash UNIQUE rule made the
--    second A a duplicate of the first, so the newest content was lost. A version is now new when
--    it differs from the location's latest version and is not a replay of one already stored.
-- 2. raw.accept_version runs as its owner (SECURITY DEFINER, fixed search_path; the owner is
--    ct_writer, not a superuser, from 0005 on). The ingest role
--    keeps EXECUTE and loses its direct writes to the version, permission and audit tables, so every
--    permission change goes through the function and leaves an audit row.
-- 3. The time a location's permissions were taken is never in the future: a future modified_at
--    could otherwise freeze the permissions against every later revocation.
-- 4. ops.dead_letter records the cursor position (CONNECTORS.md rule 4), redacted by the runner.

-- 1. Versions -------------------------------------------------------------------------------------

ALTER TABLE raw.manifest
    DROP CONSTRAINT IF EXISTS manifest_source_system_source_uri_content_hash_key;

CREATE INDEX IF NOT EXISTS manifest_location_hash_idx
    ON raw.manifest (source_system, source_uri, content_hash);
CREATE INDEX IF NOT EXISTS manifest_location_latest_idx
    ON raw.manifest (source_system, source_uri, manifest_id DESC);

-- 2 and 3. One call per envelope -----------------------------------------------------------------

-- Writes the content row, the version (when new), its snapshot of permissions, and the location's
-- permissions, in one call. The location row is locked first, so two writers of one location take
-- turns. A version is new unless it carries the same content as the location's latest version, or
-- it is a replay: the same content, source version and modification time as a stored version (a
-- cursor reset replays files that have not changed). Returns true for a new version.
CREATE OR REPLACE FUNCTION raw.accept_version(
    p_source_system  text,
    p_source_uri     text,
    p_content_hash   text,
    p_mime_type      text,
    p_source_version text,
    p_modified_at    timestamptz,
    p_ingested_at    timestamptz,
    p_load_id        text,
    p_payload        jsonb,
    p_blob_ref       text,
    p_principals     text[]
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    -- Never later than now: a source clock in the future must not hold the permissions in place.
    v_as_of    timestamptz := LEAST(COALESCE(p_modified_at, p_ingested_at), clock_timestamp());
    v_manifest bigint;
    v_held     timestamptz;
    v_latest   text;
    v_replay   boolean;
BEGIN
    IF p_principals IS NULL OR cardinality(p_principals) = 0 THEN
        RAISE EXCEPTION 'an envelope without principals is never stored';
    END IF;
    -- Checked here for every table, the snapshot included: ct.principals is comma-separated.
    IF EXISTS (
        SELECT 1 FROM unnest(p_principals) AS principal
        WHERE principal IS NULL OR principal = '' OR principal LIKE '%,%'
    ) THEN
        RAISE EXCEPTION 'a principal must be a non-empty text without a comma';
    END IF;

    INSERT INTO raw.location (source_system, source_uri, acl_as_of)
    VALUES (p_source_system, p_source_uri, v_as_of)
    ON CONFLICT (source_system, source_uri) DO NOTHING;

    SELECT acl_as_of INTO v_held
    FROM raw.location
    WHERE source_system = p_source_system AND source_uri = p_source_uri
    FOR UPDATE;
    -- Taken again after the lock: a writer that waited must not lose to an earlier clock reading.
    v_as_of := LEAST(COALESCE(p_modified_at, p_ingested_at), clock_timestamp());

    SELECT m.content_hash INTO v_latest
    FROM raw.manifest AS m
    WHERE m.source_system = p_source_system AND m.source_uri = p_source_uri
    ORDER BY m.manifest_id DESC
    LIMIT 1;

    SELECT EXISTS (
        SELECT 1 FROM raw.manifest AS m
        WHERE m.source_system = p_source_system AND m.source_uri = p_source_uri
          AND m.content_hash = p_content_hash
          AND (p_modified_at IS NOT NULL OR p_source_version IS NOT NULL)
          AND m.modified_at IS NOT DISTINCT FROM p_modified_at
          AND m.source_version IS NOT DISTINCT FROM p_source_version
    ) INTO v_replay;

    INSERT INTO stg.content (content_hash, mime_type, first_load_id)
    VALUES (p_content_hash, p_mime_type, p_load_id)
    ON CONFLICT (content_hash) DO NOTHING;

    IF v_latest IS DISTINCT FROM p_content_hash AND NOT v_replay THEN
        INSERT INTO raw.manifest (
            source_system, source_uri, content_hash, mime_type, source_version,
            modified_at, ingested_at, load_id, payload, blob_ref
        )
        VALUES (
            p_source_system, p_source_uri, p_content_hash, p_mime_type, p_source_version,
            p_modified_at, p_ingested_at, p_load_id, p_payload, p_blob_ref
        )
        RETURNING manifest_id INTO v_manifest;

        INSERT INTO raw.manifest_acl (manifest_id, principal)
        SELECT v_manifest, principal FROM unnest(p_principals) AS principal
        ON CONFLICT DO NOTHING;
    END IF;

    IF v_as_of >= v_held THEN
        UPDATE raw.location
        SET acl_as_of = v_as_of
        WHERE source_system = p_source_system AND source_uri = p_source_uri;

        WITH removed AS (
            DELETE FROM raw.location_acl
            WHERE source_system = p_source_system AND source_uri = p_source_uri
              AND NOT (principal = ANY (p_principals))
            RETURNING principal
        ), added AS (
            INSERT INTO raw.location_acl (source_system, source_uri, principal, granted_load_id)
            SELECT p_source_system, p_source_uri, principal, p_load_id
            FROM unnest(p_principals) AS principal
            ON CONFLICT DO NOTHING
            RETURNING principal
        )
        INSERT INTO raw.acl_audit (source_system, source_uri, principal, change, as_of, load_id)
        SELECT p_source_system, p_source_uri, principal, 'revoked', v_as_of, p_load_id FROM removed
        UNION ALL
        SELECT p_source_system, p_source_uri, principal, 'granted', v_as_of, p_load_id FROM added;
    END IF;

    RETURN v_manifest IS NOT NULL;
END
$$;

REVOKE ALL ON FUNCTION raw.accept_version(
    text, text, text, text, text, timestamptz, timestamptz, text, jsonb, text, text[]
) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION raw.accept_version(
    text, text, text, text, text, timestamptz, timestamptz, text, jsonb, text, text[]
) TO ct_ingest;

-- The ingest role writes versions and permissions only through raw.accept_version. It keeps its
-- reads, and its direct writes to the operational tables (ops.cursor, ops.dead_letter).
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON
    raw.manifest, raw.manifest_acl, raw.location, raw.location_acl, raw.acl_audit, stg.content
    FROM ct_ingest;
REVOKE USAGE ON ALL SEQUENCES IN SCHEMA raw FROM ct_ingest;

-- Its row policies shrink to match: read only, so a privilege granted back by mistake does not
-- become a write path at once. raw.accept_version runs as its owner and is not bound by them.
-- (0005 makes ct_writer the owner; ct_writer is bound by its own writer_* policies instead.)
DROP POLICY IF EXISTS ingest_all ON raw.manifest;
DROP POLICY IF EXISTS ingest_read ON raw.manifest;
CREATE POLICY ingest_read ON raw.manifest FOR SELECT TO ct_ingest USING (true);
DROP POLICY IF EXISTS ingest_all ON raw.manifest_acl;
DROP POLICY IF EXISTS ingest_read ON raw.manifest_acl;
CREATE POLICY ingest_read ON raw.manifest_acl FOR SELECT TO ct_ingest USING (true);
DROP POLICY IF EXISTS ingest_all ON raw.location;
DROP POLICY IF EXISTS ingest_read ON raw.location;
CREATE POLICY ingest_read ON raw.location FOR SELECT TO ct_ingest USING (true);
DROP POLICY IF EXISTS ingest_all ON raw.location_acl;
DROP POLICY IF EXISTS ingest_read ON raw.location_acl;
CREATE POLICY ingest_read ON raw.location_acl FOR SELECT TO ct_ingest USING (true);
DROP POLICY IF EXISTS ingest_all ON stg.content;
DROP POLICY IF EXISTS ingest_read ON stg.content;
CREATE POLICY ingest_read ON stg.content FOR SELECT TO ct_ingest USING (true);
DROP POLICY IF EXISTS ingest_insert ON raw.acl_audit;

-- A location whose permissions were taken "in the future" (before this fix) is brought back to now,
-- so the next envelope can change them again. The permissions themselves are not touched.
UPDATE raw.location SET acl_as_of = now() WHERE acl_as_of > now();

-- 4. Dead letters ---------------------------------------------------------------------------------

ALTER TABLE ops.dead_letter ADD COLUMN IF NOT EXISTS cursor_position text;
