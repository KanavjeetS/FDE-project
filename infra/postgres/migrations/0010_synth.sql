-- Phase 3, task 3.9: synthetic layer. Two R6 price columns, the generator registry, new load-run
-- steps, and catalog classes for the columns the synthetic layer writes. Idempotent.

-- 1. R6 needs old and new unit price per Change Price event (DESIGN §2). Not in _ont_hash (ProcessEvent
--    is not bridged); task 3.13 decides whether the pack gets them (§11.2).
ALTER TABLE ont.process_event ADD COLUMN IF NOT EXISTS price_before_eur numeric(18,2);
ALTER TABLE ont.process_event ADD COLUMN IF NOT EXISTS price_after_eur  numeric(18,2);

-- 2. One row per generator per synth run.
CREATE TABLE IF NOT EXISTS stg.syn_run (
    load_id          text NOT NULL,
    generator        text NOT NULL,
    version          text NOT NULL,
    seed_fingerprint text NOT NULL,
    params           jsonb NOT NULL,      -- calibration values; never the seed
    rows_out         integer NOT NULL,
    output_sha256    text NOT NULL,
    counts           jsonb NOT NULL,      -- {table: {inserted, updated, unchanged}}
    finished_at      timestamptz NOT NULL,
    CONSTRAINT syn_run_pkey PRIMARY KEY (load_id, generator),
    CONSTRAINT syn_run_fp_check CHECK (seed_fingerprint ~ '^[0-9a-f]{16}$'),
    CONSTRAINT syn_run_sha_check CHECK (output_sha256 ~ '^[0-9a-f]{64}$')
);
REVOKE ALL ON stg.syn_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON stg.syn_run TO ct_loader;

-- 3. Steps of later tasks.
ALTER TABLE ops.load_run DROP CONSTRAINT IF EXISTS load_run_step_check;
ALTER TABLE ops.load_run ADD CONSTRAINT load_run_step_check CHECK (step IN ('land', 'stage_xes',
    'stage_ocel', 'dq_bpi', 'sim_p2p', 'build_ont', 'crosscheck', 'synth', 'sample', 'project',
    'snapshot', 'remove_fixture'));

-- 4. Catalog: INSERT ... ON CONFLICT in the 0006 row format (bridge.provenance.parse_catalog reads it).
INSERT INTO ont.property (object_type, name, datatype, provenance_class, source_system, source_field, transform_ref) VALUES
    ('process_event', 'price_before_eur', 'Float', 'synthetic', 'bpi', NULL, 'ct_loader.synth.prices'),
    ('process_event', 'price_after_eur', 'Float', 'synthetic', 'bpi', NULL, 'ct_loader.synth.prices'),
    ('purchase_order', 'approved_by_id', 'link:ApprovedBy', 'assigned_for_teaching', 'bpi', NULL, 'ct_loader.synth.authority'),
    ('supplier', 'payment_terms', 'String', 'synthetic', 'bpi', NULL, 'ct_loader.synth.terms'),
    ('invoice', 'due_date', 'Date', 'derived', 'bpi', NULL, 'ct_loader.synth.terms'),
    ('legal_entity', 'lei', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'legal_name', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'status', 'enum:LeiStatus', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'jurisdiction', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'reporting_exceptions', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'parent_id', 'link:ChildOf', 'assigned_for_teaching', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('email', 'message_id', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'subject', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'sent_at', 'DateTime', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'direction', 'enum:EmailDirection', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'status', 'enum:EmailStatus', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'supplier_id', 'link:Concerns', 'assigned_for_teaching', 'synthetic', NULL, 'ct_loader.synth.email')
ON CONFLICT (object_type, name) DO UPDATE SET datatype = EXCLUDED.datatype,
    provenance_class = EXCLUDED.provenance_class, source_system = EXCLUDED.source_system,
    transform_ref = EXCLUDED.transform_ref;          -- source_field stays 0008's
UPDATE ont.property SET source_system = 'synthetic'
WHERE object_type IN ('legal_entity', 'email') AND source_system IS DISTINCT FROM 'synthetic';
