-- Phase 3, task 3.14: schema trainer for the planted-case records (DESIGN §4, §10; D7). Idempotent.
--   ct_trainer        NOLOGIN; owns schema trainer; may change ont rows (planting), never the catalog.
--   ct_trainer_login  LOGIN; password set only by trainer/scripts/init_env.sh, never in git.
-- No other role gets any right on schema trainer. ct_app is NOT a member of ct_trainer.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_trainer') THEN CREATE ROLE ct_trainer NOLOGIN; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_trainer_login') THEN CREATE ROLE ct_trainer_login LOGIN; END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ct_trainer_login', current_database());
END $$;
ALTER ROLE ct_trainer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE ct_trainer_login LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_trainer TO ct_trainer_login WITH INHERIT FALSE, SET TRUE;

CREATE SCHEMA IF NOT EXISTS trainer AUTHORIZATION ct_trainer;
REVOKE ALL ON SCHEMA trainer FROM PUBLIC;

CREATE TABLE IF NOT EXISTS trainer.plant_run (
    run_id           text NOT NULL PRIMARY KEY,            -- plant-<UTC yyyymmddThhmmssZ>
    set_name         text NOT NULL CHECK (set_name IN ('public', 'hidden')),
    command          text NOT NULL CHECK (command IN ('select', 'apply', 'revert', 'check')),
    seed_fingerprint text NOT NULL CHECK (seed_fingerprint ~ '^[0-9a-f]{16}$'),
    tolerance_eur    numeric(18,2) NOT NULL,
    database_name    text NOT NULL,
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    status           text NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    counts           jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS trainer.planted_case (
    set_name    text NOT NULL CHECK (set_name IN ('public', 'hidden')),
    case_id     text NOT NULL,                             -- e.g. P-R1-1, C-R3-2
    kind        text NOT NULL CHECK (kind IN ('planted', 'control')),
    case_group  text NOT NULL,                             -- R1..R8, DQ, X
    expected    jsonb NOT NULL,                            -- {"fire": [...], "not_fire": [...]}
    targets     jsonb NOT NULL,                            -- {"po": [...], "poi": [...], ...} keys
    time_window text NOT NULL CHECK (time_window IN ('history', 'open', 'none')),
    knowable_at timestamptz,
    case_version text NOT NULL,
    selected_by text NOT NULL REFERENCES trainer.plant_run (run_id),
    PRIMARY KEY (set_name, case_id)
);
CREATE TABLE IF NOT EXISTS trainer.planted_value (
    set_name     text NOT NULL,
    case_id      text NOT NULL,
    table_name   text NOT NULL,
    object_key   text NOT NULL,                            -- ont id, or event_id|object_key|qualifier for event_object
    column_name  text NOT NULL,                            -- '*' for an inserted row
    op           text NOT NULL CHECK (op IN ('update', 'insert')),
    value_before jsonb,                                    -- NULL for an insert
    value_after  jsonb NOT NULL,
    applied_by   text NOT NULL REFERENCES trainer.plant_run (run_id),
    PRIMARY KEY (set_name, table_name, object_key, column_name),
    FOREIGN KEY (set_name, case_id) REFERENCES trainer.planted_case (set_name, case_id)
);
ALTER TABLE trainer.plant_run OWNER TO ct_trainer;
ALTER TABLE trainer.planted_case OWNER TO ct_trainer;
ALTER TABLE trainer.planted_value OWNER TO ct_trainer;
REVOKE ALL ON trainer.plant_run, trainer.planted_case, trainer.planted_value FROM PUBLIC;

GRANT USAGE ON SCHEMA ont, stg TO ct_trainer;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_trainer;
GRANT SELECT ON stg.bpi_event, stg.bpi_case TO ct_trainer;
GRANT INSERT, UPDATE, DELETE ON ont.process_event, ont.event_object, ont.invoice, ont.goods_receipt,
    ont.payment, ont.purchase_requisition, ont.purchase_order, ont.supplier TO ct_trainer;
-- DELETE is used only by `revert` for rows the planter inserted (trainer.planted_value op 'insert').
