-- Phase 1, task 1.9: the application logs in without superuser rights (ADR-14 item A, ADR-15).
-- Applied by `make db-migrate` after 0004, in the same transaction. Idempotent: safe to run again.
--
-- ct_app     the application's login. Not a superuser, cannot create roles or databases, cannot
--            bypass row-level security. A member of ct_ingest only, so RESET ROLE leaves it with
--            the ingest rights and nothing more. Its password is set by infra/scripts/db_app_role.sh
--            from PG_APP_PASSWORD in .env (filled by `make env`); this file never holds one.
-- ct_writer  owns raw.accept_version, so the function no longer runs as the superuser that ran
--            the migrations. Nobody logs in as it and no role is a member of it. It holds exactly
--            the table rights the function needs, under row-level policies of its own.

-- 1. Roles ---------------------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_writer') THEN
        CREATE ROLE ct_writer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_app') THEN
        -- LOGIN with no password: no one can sign in until db_app_role.sh sets one.
        CREATE ROLE ct_app LOGIN;
    END IF;
END
$$;

ALTER ROLE ct_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE ct_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT
    CONNECTION LIMIT 20;
GRANT ct_ingest TO ct_app;

-- 2. The function owner ---------------------------------------------------------------------------

GRANT USAGE ON SCHEMA raw, stg TO ct_writer;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA raw TO ct_writer;
GRANT SELECT, INSERT ON raw.manifest, raw.manifest_acl, stg.content TO ct_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON raw.location, raw.location_acl TO ct_writer;
GRANT INSERT ON raw.acl_audit TO ct_writer;

DROP POLICY IF EXISTS writer_all ON raw.manifest;
CREATE POLICY writer_all ON raw.manifest FOR ALL TO ct_writer USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS writer_all ON raw.manifest_acl;
CREATE POLICY writer_all ON raw.manifest_acl FOR ALL TO ct_writer USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS writer_all ON raw.location;
CREATE POLICY writer_all ON raw.location FOR ALL TO ct_writer USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS writer_all ON raw.location_acl;
CREATE POLICY writer_all ON raw.location_acl FOR ALL TO ct_writer USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS writer_insert ON raw.acl_audit;
CREATE POLICY writer_insert ON raw.acl_audit FOR INSERT TO ct_writer WITH CHECK (true);
DROP POLICY IF EXISTS writer_all ON stg.content;
CREATE POLICY writer_all ON stg.content FOR ALL TO ct_writer USING (true) WITH CHECK (true);

ALTER FUNCTION raw.accept_version(
    text, text, text, text, text, timestamptz, timestamptz, text, jsonb, text, text[]
) OWNER TO ct_writer;
