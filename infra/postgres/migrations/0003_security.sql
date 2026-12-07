-- Phase 1, task 1.2b: roles, row-level security and access per location (ADR-11, ADR-12).
-- Applied by `make db-migrate` after 0002. Idempotent: safe to run again.
--
-- ct_ingest   writes raw, stg and ops through the connectors. Nobody logs in as it: the service
--             account is granted membership and runs SET ROLE.
-- ct_reader   reads raw and stg. Row-level policies decide what it sees (ADR-11).
-- raw.location      one row per location: when its current permissions were taken (acl_as_of).
-- raw.location_acl  the current principals of each location. Access is decided from this table.
-- raw.acl_audit     one row per grant or revocation, so a permission change can be traced.
-- raw.manifest_acl (0002) is now a snapshot of the permissions a version was ingested under.
-- raw.accept_version writes one envelope and its location permissions in one database call.

-- 1. Roles ---------------------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_ingest') THEN
        CREATE ROLE ct_ingest NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_reader') THEN
        CREATE ROLE ct_reader NOLOGIN;
    END IF;
END
$$;

-- 2. Location permissions ------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS raw.location (
    source_system text NOT NULL CHECK (source_system ~ '^[a-z][a-z0-9_]*$'),
    source_uri    text NOT NULL CHECK (source_uri <> '' AND btrim(source_uri) = source_uri),
    acl_as_of     timestamptz NOT NULL,
    PRIMARY KEY (source_system, source_uri)
);

CREATE TABLE IF NOT EXISTS raw.location_acl (
    source_system   text NOT NULL,
    source_uri      text NOT NULL,
    principal       text NOT NULL CHECK (principal <> '' AND principal NOT LIKE '%,%'),
    granted_load_id text NOT NULL,
    PRIMARY KEY (source_system, source_uri, principal),
    FOREIGN KEY (source_system, source_uri)
        REFERENCES raw.location (source_system, source_uri) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS raw.acl_audit (
    acl_audit_id  bigserial PRIMARY KEY,
    source_system text NOT NULL,
    source_uri    text NOT NULL,
    principal     text NOT NULL,
    change        text NOT NULL CHECK (change IN ('granted', 'revoked')),
    as_of         timestamptz NOT NULL,
    load_id       text NOT NULL,
    recorded_at   timestamptz NOT NULL DEFAULT now()
);

-- Backfill: a location that has no current permissions yet takes those of its latest version.
-- Only locations without any permission row are touched, so re-running this never restores a
-- principal that has since been revoked.
INSERT INTO raw.location (source_system, source_uri, acl_as_of)
SELECT DISTINCT ON (m.source_system, m.source_uri)
       m.source_system, m.source_uri, COALESCE(m.modified_at, m.ingested_at)
FROM raw.manifest AS m
ORDER BY m.source_system, m.source_uri, m.ingested_at DESC, m.manifest_id DESC
ON CONFLICT (source_system, source_uri) DO NOTHING;

INSERT INTO raw.location_acl (source_system, source_uri, principal, granted_load_id)
SELECT latest.source_system, latest.source_uri, snapshot.principal, latest.load_id
FROM (
    SELECT DISTINCT ON (m.source_system, m.source_uri) m.*
    FROM raw.manifest AS m
    ORDER BY m.source_system, m.source_uri, m.ingested_at DESC, m.manifest_id DESC
) AS latest
JOIN raw.manifest_acl AS snapshot ON snapshot.manifest_id = latest.manifest_id
WHERE NOT EXISTS (
    SELECT 1 FROM raw.location_acl AS current
    WHERE current.source_system = latest.source_system AND current.source_uri = latest.source_uri
)
ON CONFLICT DO NOTHING;

-- 3. The principals of the current transaction --------------------------------------------------

-- The application sets ct.principals (comma-separated) with set_config(..., true) inside its
-- transaction, after it has verified the user. Unset or empty means no principals, so no row.
CREATE OR REPLACE FUNCTION raw.ct_principals() RETURNS text[]
LANGUAGE sql STABLE
AS $$
    SELECT string_to_array(nullif(current_setting('ct.principals', true), ''), ',')
$$;

-- 4. One call per envelope -----------------------------------------------------------------------

-- Writes the content row, the version (new or known), its snapshot of permissions, and the
-- location's permissions. The location's permissions change only when this envelope is not older
-- than the ones held (a stale replay cannot re-grant a revoked principal). Runs as the caller
-- (SECURITY INVOKER), so ct_ingest's grants and policies apply. Returns true for a new version.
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
AS $$
DECLARE
    v_as_of    timestamptz := COALESCE(p_modified_at, p_ingested_at);
    v_manifest bigint;
    v_held     timestamptz;
BEGIN
    INSERT INTO stg.content (content_hash, mime_type, first_load_id)
    VALUES (p_content_hash, p_mime_type, p_load_id)
    ON CONFLICT (content_hash) DO NOTHING;

    INSERT INTO raw.manifest (
        source_system, source_uri, content_hash, mime_type, source_version,
        modified_at, ingested_at, load_id, payload, blob_ref
    )
    VALUES (
        p_source_system, p_source_uri, p_content_hash, p_mime_type, p_source_version,
        p_modified_at, p_ingested_at, p_load_id, p_payload, p_blob_ref
    )
    ON CONFLICT (source_system, source_uri, content_hash) DO NOTHING
    RETURNING manifest_id INTO v_manifest;

    IF v_manifest IS NOT NULL THEN
        INSERT INTO raw.manifest_acl (manifest_id, principal)
        SELECT v_manifest, principal FROM unnest(p_principals) AS principal
        ON CONFLICT DO NOTHING;
    END IF;

    INSERT INTO raw.location (source_system, source_uri, acl_as_of)
    VALUES (p_source_system, p_source_uri, v_as_of)
    ON CONFLICT (source_system, source_uri) DO NOTHING;

    SELECT acl_as_of INTO v_held
    FROM raw.location
    WHERE source_system = p_source_system AND source_uri = p_source_uri
    FOR UPDATE;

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

-- 5. Grants --------------------------------------------------------------------------------------

REVOKE ALL ON SCHEMA raw, stg, ops FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA raw, stg, ops FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA raw, stg, ops FROM PUBLIC;
REVOKE ALL ON FUNCTION raw.ct_principals(), raw.accept_version(
    text, text, text, text, text, timestamptz, timestamptz, text, jsonb, text, text[]
) FROM PUBLIC;

GRANT USAGE ON SCHEMA raw, stg, ops TO ct_ingest;
GRANT USAGE ON SCHEMA raw, stg TO ct_reader;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA raw, ops TO ct_ingest;

GRANT SELECT, INSERT ON raw.manifest, raw.manifest_acl, stg.content TO ct_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON raw.location, raw.location_acl TO ct_ingest;
GRANT INSERT ON raw.acl_audit TO ct_ingest;
GRANT SELECT, INSERT, UPDATE ON ops.cursor TO ct_ingest;
GRANT SELECT, INSERT ON ops.dead_letter TO ct_ingest;
GRANT EXECUTE ON FUNCTION raw.ct_principals(), raw.accept_version(
    text, text, text, text, text, timestamptz, timestamptz, text, jsonb, text, text[]
) TO ct_ingest;

GRANT SELECT ON raw.manifest, raw.manifest_acl, raw.location_acl, stg.content TO ct_reader;
GRANT EXECUTE ON FUNCTION raw.ct_principals() TO ct_reader;

-- 6. Row-level security --------------------------------------------------------------------------

ALTER TABLE raw.manifest ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.manifest_acl ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.location ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.location_acl ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.acl_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE stg.content ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS ingest_all ON raw.manifest;
CREATE POLICY ingest_all ON raw.manifest FOR ALL TO ct_ingest USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS read_visible ON raw.manifest;
CREATE POLICY read_visible ON raw.manifest FOR SELECT TO ct_reader
    USING (EXISTS (
        SELECT 1 FROM raw.location_acl AS grant_row
        WHERE grant_row.source_system = manifest.source_system
          AND grant_row.source_uri = manifest.source_uri
          AND grant_row.principal = ANY (raw.ct_principals())
    ));

DROP POLICY IF EXISTS ingest_all ON raw.manifest_acl;
CREATE POLICY ingest_all ON raw.manifest_acl FOR ALL TO ct_ingest USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS read_visible ON raw.manifest_acl;
CREATE POLICY read_visible ON raw.manifest_acl FOR SELECT TO ct_reader
    USING (EXISTS (
        SELECT 1 FROM raw.manifest AS version WHERE version.manifest_id = manifest_acl.manifest_id
    ));

DROP POLICY IF EXISTS ingest_all ON raw.location;
CREATE POLICY ingest_all ON raw.location FOR ALL TO ct_ingest USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS ingest_all ON raw.location_acl;
CREATE POLICY ingest_all ON raw.location_acl FOR ALL TO ct_ingest USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS read_own ON raw.location_acl;
CREATE POLICY read_own ON raw.location_acl FOR SELECT TO ct_reader
    USING (principal = ANY (raw.ct_principals()));

DROP POLICY IF EXISTS ingest_insert ON raw.acl_audit;
CREATE POLICY ingest_insert ON raw.acl_audit FOR INSERT TO ct_ingest WITH CHECK (true);

DROP POLICY IF EXISTS ingest_all ON stg.content;
CREATE POLICY ingest_all ON stg.content FOR ALL TO ct_ingest USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS read_visible ON stg.content;
CREATE POLICY read_visible ON stg.content FOR SELECT TO ct_reader
    USING (EXISTS (
        SELECT 1 FROM raw.manifest AS version
        WHERE version.content_hash = stg.content.content_hash
    ));
