-- Phase 3, task 3.2: typed stg tables for BPI 2019 (XES and OCEL) and the simulated P2P log,
-- the load-run log, the land function and the loader role. Idempotent: safe to run again.
-- Applied by `make db-migrate` after 0006, in the same transaction.
--   ct_loader  NOLOGIN. Writes the typed stg tables and ont (insert/update, never delete), reads
--              raw.manifest. ct_app reaches it only through SET ROLE (same pattern as ct_bridge, ADR-16).

-- 1. Role ---------------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_loader') THEN
        CREATE ROLE ct_loader NOLOGIN;
    END IF;
END
$$;
ALTER ROLE ct_loader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_loader TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 2. Key helper (same character rule as bridge/keys.py make_key) ------------------------------------
CREATE OR REPLACE FUNCTION stg.ct_key(p_prefix text, p_source text, p_natural text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT p_prefix || '.' || p_source || '.' || regexp_replace(p_natural, '[^A-Za-z0-9._@-]', '-', 'g') $$;

-- 3. BPI 2019 XES ---------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg.bpi_case (
    case_id                   text NOT NULL,           -- trace concept:name [M]
    purchasing_document       text NOT NULL,
    item                      text NOT NULL,
    company                   text NOT NULL,
    vendor                    text NOT NULL,
    vendor_name               text,
    document_type             text,
    item_type                 text,
    item_category             text,
    spend_area_text           text,
    sub_spend_area_text       text,
    spend_classification_text text,
    gr_based_inv_verif        boolean,
    goods_receipt             boolean,
    source                    text,
    doc_category_name         text,
    attrs                     jsonb NOT NULL,          -- every trace attribute as written (ADR-13 item 4)
    _load_id                  text NOT NULL,
    _loaded_at                timestamptz NOT NULL,
    _row_hash                 text NOT NULL,
    CONSTRAINT bpi_case_pkey PRIMARY KEY (case_id),
    CONSTRAINT bpi_case_row_hash_check CHECK (_row_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS bpi_case_po_idx ON stg.bpi_case (company, purchasing_document);
CREATE INDEX IF NOT EXISTS bpi_case_vendor_idx ON stg.bpi_case (vendor);

CREATE TABLE IF NOT EXISTS stg.bpi_event (
    event_id      text NOT NULL,                       -- <case_id>.<seq zero-padded to 4>
    case_id       text NOT NULL,
    seq           integer NOT NULL,                    -- 1-based position in the trace, file order
    activity      text NOT NULL,
    ts_raw        text NOT NULL,                       -- time:timestamp exactly as written
    occurred_at   timestamptz NOT NULL,
    user_code     text,                                -- event attribute User [M]
    org_resource  text,                                -- org:resource [M]
    net_worth_raw text,                                -- Cumulative net worth (EUR), as written [M]
    net_worth_eur numeric,                             -- unrounded parse of net_worth_raw
    attrs         jsonb NOT NULL,
    ts_quality    text NOT NULL DEFAULT 'OK',
    tie_group     text,
    _load_id      text NOT NULL,
    _loaded_at    timestamptz NOT NULL,
    _row_hash     text NOT NULL,
    CONSTRAINT bpi_event_pkey PRIMARY KEY (event_id),
    CONSTRAINT bpi_event_case_seq_key UNIQUE (case_id, seq),
    CONSTRAINT bpi_event_case_fk FOREIGN KEY (case_id) REFERENCES stg.bpi_case (case_id),
    CONSTRAINT bpi_event_seq_check CHECK (seq BETWEEN 1 AND 9999),
    CONSTRAINT bpi_event_ts_quality_check CHECK (ts_quality IN ('OK', 'PRE_2018', 'FUTURE', 'TIED')),
    CONSTRAINT bpi_event_row_hash_check CHECK (_row_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS bpi_event_order_idx ON stg.bpi_event (occurred_at, event_id);
CREATE INDEX IF NOT EXISTS bpi_event_activity_idx ON stg.bpi_event (activity, case_id);
CREATE INDEX IF NOT EXISTS bpi_event_user_idx ON stg.bpi_event (user_code);

-- 4. BPI 2019 OCEL (task 3.6 fills these; DDL only here) ------------------------------------------
CREATE TABLE IF NOT EXISTS stg.ocel_object (
    object_id   text NOT NULL,
    object_type text NOT NULL,
    attrs       jsonb NOT NULL,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT ocel_object_pkey PRIMARY KEY (object_id)
);
CREATE TABLE IF NOT EXISTS stg.ocel_event (
    event_id    text NOT NULL,
    event_type  text NOT NULL,
    ts_raw      text NOT NULL,
    occurred_at timestamptz NOT NULL,
    attrs       jsonb NOT NULL,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT ocel_event_pkey PRIMARY KEY (event_id)
);
CREATE TABLE IF NOT EXISTS stg.ocel_e2o (
    event_id   text NOT NULL,
    object_id  text NOT NULL,
    qualifier  text NOT NULL,
    _load_id   text NOT NULL,
    _loaded_at timestamptz NOT NULL,
    CONSTRAINT ocel_e2o_pkey PRIMARY KEY (event_id, object_id, qualifier),
    CONSTRAINT ocel_e2o_event_fk FOREIGN KEY (event_id) REFERENCES stg.ocel_event (event_id)
);
CREATE INDEX IF NOT EXISTS ocel_e2o_object_idx ON stg.ocel_e2o (object_id);
CREATE INDEX IF NOT EXISTS ocel_event_type_idx ON stg.ocel_event (event_type);

-- 5. Simulated P2P log (ONTOLOGY_REQUIREMENTS §6) ------------------------------------------------
CREATE TABLE IF NOT EXISTS stg.sim_object (
    object_id   text NOT NULL,                         -- e.g. PO3411, Invoice8363
    object_type text NOT NULL,                         -- e.g. 'Purchase Order'
    attrs       jsonb NOT NULL,                        -- {name: text as written}
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT sim_object_pkey PRIMARY KEY (object_id),
    CONSTRAINT sim_object_type_check CHECK (object_type IN ('Purchase Requisition', 'Purchase Order',
        'Goods Receipt', 'Invoice', 'Payment', 'Supplier'))
);
CREATE TABLE IF NOT EXISTS stg.sim_event (
    event_id    text NOT NULL,                         -- e.g. E1
    event_no    integer NOT NULL,                      -- numeric part of event_id, for ordering
    event_type  text NOT NULL,
    ts_raw      text NOT NULL,
    occurred_at timestamptz NOT NULL,
    user_code   text,
    cost_center text,
    location    text,
    attrs       jsonb NOT NULL,
    ts_quality  text NOT NULL DEFAULT 'OK',
    tie_group   text,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT sim_event_pkey PRIMARY KEY (event_id),
    CONSTRAINT sim_event_no_key UNIQUE (event_no),
    CONSTRAINT sim_event_ts_quality_check CHECK (ts_quality IN ('OK', 'PRE_2018', 'FUTURE', 'TIED'))
);
CREATE TABLE IF NOT EXISTS stg.sim_e2o (
    event_id   text NOT NULL,
    object_id  text NOT NULL,
    qualifier  text NOT NULL,                          -- as written ('None' in this file)
    ordinal    integer NOT NULL,                       -- position in the event's <objects>
    _load_id   text NOT NULL,
    _loaded_at timestamptz NOT NULL,
    CONSTRAINT sim_e2o_pkey PRIMARY KEY (event_id, object_id, qualifier),
    CONSTRAINT sim_e2o_event_fk FOREIGN KEY (event_id) REFERENCES stg.sim_event (event_id),
    CONSTRAINT sim_e2o_object_fk FOREIGN KEY (object_id) REFERENCES stg.sim_object (object_id)
);
CREATE INDEX IF NOT EXISTS sim_e2o_object_idx ON stg.sim_e2o (object_id);

-- 6. Load runs ---------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ops.load_run (
    load_id       text NOT NULL,                       -- <step>-<UTC yyyymmddThhmmssZ>
    step          text NOT NULL,
    source_system text,
    file_sha256   text,
    started_at    timestamptz NOT NULL,
    finished_at   timestamptz,
    status        text NOT NULL,
    counts        jsonb NOT NULL DEFAULT '{}'::jsonb,  -- {table: {inserted, updated, unchanged, stale}}
    CONSTRAINT load_run_pkey PRIMARY KEY (load_id),
    CONSTRAINT load_run_step_check CHECK (step IN ('land', 'stage_xes', 'stage_ocel', 'dq_bpi',
        'sim_p2p', 'build_ont', 'crosscheck', 'synth', 'project')),
    CONSTRAINT load_run_status_check CHECK (status IN ('running', 'ok', 'failed')),
    CONSTRAINT load_run_sha_check CHECK (file_sha256 IS NULL OR file_sha256 ~ '^[0-9a-f]{64}$')
);

-- 7. Land: one file version with its licence, through raw.accept_version ---------------------------
GRANT UPDATE (licence) ON raw.manifest TO ct_writer;

CREATE OR REPLACE FUNCTION raw.land_file(
    p_source_system  text,
    p_source_uri     text,
    p_content_hash   text,
    p_mime_type      text,
    p_source_version text,
    p_modified_at    timestamptz,
    p_ingested_at    timestamptz,
    p_load_id        text,
    p_blob_ref       text,
    p_licence        text,
    p_principals     text[]
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_new boolean;
BEGIN
    IF p_licence IS NULL OR p_licence = '' OR p_licence = 'unknown' THEN
        RAISE EXCEPTION 'a landed file needs its licence';
    END IF;
    v_new := raw.accept_version(p_source_system, p_source_uri, p_content_hash, p_mime_type,
        p_source_version, p_modified_at, p_ingested_at, p_load_id, NULL, p_blob_ref, p_principals);
    -- The licence is written once: only a row still marked 'unknown' changes.
    UPDATE raw.manifest SET licence = p_licence
    WHERE source_system = p_source_system AND source_uri = p_source_uri
      AND content_hash = p_content_hash AND licence = 'unknown';
    RETURN v_new;
END
$$;
ALTER FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    OWNER TO ct_writer;
REVOKE ALL ON FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    FROM PUBLIC;

-- 8. Grants -----------------------------------------------------------------------------------------
-- New stg tables: no RLS (not per-location content); ct_reader and ct_ingest get nothing on them.
REVOKE ALL ON stg.bpi_case, stg.bpi_event, stg.ocel_object, stg.ocel_event, stg.ocel_e2o,
    stg.sim_object, stg.sim_event, stg.sim_e2o, ops.load_run FROM PUBLIC;
REVOKE ALL ON FUNCTION stg.ct_key(text, text, text) FROM PUBLIC;

GRANT USAGE ON SCHEMA raw, stg, ops, ont TO ct_loader;
GRANT SELECT ON raw.manifest TO ct_loader;
DROP POLICY IF EXISTS loader_read ON raw.manifest;
CREATE POLICY loader_read ON raw.manifest FOR SELECT TO ct_loader USING (true);
GRANT EXECUTE ON FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    TO ct_loader;
GRANT EXECUTE ON FUNCTION stg.ct_key(text, text, text) TO ct_loader;
GRANT SELECT, INSERT, UPDATE ON stg.bpi_case, stg.bpi_event, stg.ocel_object, stg.ocel_event,
    stg.ocel_e2o, stg.sim_object, stg.sim_event, stg.sim_e2o TO ct_loader;
GRANT SELECT, INSERT, UPDATE ON ops.load_run TO ct_loader;
-- ont: insert and update only; no DELETE, no TRUNCATE (ADR-6: ont keeps the full history).
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA ont TO ct_loader;
REVOKE INSERT, UPDATE ON ont.property FROM ct_loader;   -- the catalog changes only by migration
