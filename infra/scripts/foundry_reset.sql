-- Empties open-foundry's data for the Gate 2 fresh-tenant run (make foundry-reset CONFIRM=yes).
-- Deletes: ontology objects, links and their history, audit, consent, lineage, and the OpenFGA
-- relationship tuples with their changelog.
-- Keeps: Keycloak (schema openfoundry), the schema registry and migration ledger, the OpenFGA store
-- and authorization models, the AGE catalog, and any backup schema.
-- Run in one transaction (psql -1). No CASCADE: an unexpected foreign key stops the whole reset.
DO $$
DECLARE
  targets text;
BEGIN
  IF current_database() <> 'openfoundry' THEN
    RAISE EXCEPTION 'foundry reset runs only against the openfoundry database';
  END IF;
  IF to_regclass('public.databasechangelog') IS NOT NULL THEN
    RAISE EXCEPTION 'Keycloak tables are in schema public: reset refused';
  END IF;
  SELECT string_agg(format('%I.%I', schemaname, tablename), ', ' ORDER BY schemaname, tablename)
    INTO targets
    FROM pg_tables
   WHERE schemaname IN ('audit', 'consent', 'lineage')
      OR (schemaname = 'public'
          AND tablename NOT IN ('_schema_migrations', 'store', 'authorization_model',
                                'assertion', 'goose_db_version'));
  EXECUTE 'TRUNCATE TABLE ' || targets;
END
$$;
