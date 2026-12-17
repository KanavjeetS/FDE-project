-- Phase 4: the logic layer (DESIGN §6; PHASE_4_PLAN §4). Role ct_logic, feature tables, the replay
-- clock, logic runs, exception evidence and history, the feature catalog and the per-PO inbox.
-- Idempotent. ct_logic never deletes from ont and has no right on schema trainer.

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_logic') THEN CREATE ROLE ct_logic NOLOGIN; END IF;
END $$;
ALTER ROLE ct_logic NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_logic TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 1. Clock and runs
CREATE TABLE IF NOT EXISTS ops.clock (
    id             text NOT NULL,
    as_of          timestamptz NOT NULL,
    mode           text NOT NULL,
    step_seconds   integer NOT NULL DEFAULT 604800,
    updated_run_id text,
    updated_at     timestamptz NOT NULL,
    CONSTRAINT clock_pkey PRIMARY KEY (id),
    CONSTRAINT clock_id_check CHECK (id = 'main'),
    CONSTRAINT clock_mode_check CHECK (mode IN ('FROZEN', 'STEPPING')),
    CONSTRAINT clock_step_check CHECK (step_seconds > 0)
);
CREATE TABLE IF NOT EXISTS ops.logic_run (
    run_id           text NOT NULL,
    as_of            timestamptz NOT NULL,
    engine           text NOT NULL,
    rules            jsonb NOT NULL,          -- {"R1": "R1-1+ab12cd34", ...}
    settings         jsonb NOT NULL,          -- tolerance_cents, dup thresholds, resolve_entities, config sha256
    data_fingerprint text NOT NULL,
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    status           text NOT NULL,
    counts           jsonb NOT NULL DEFAULT '{}'::jsonb,
    export_sha256    text,
    CONSTRAINT logic_run_pkey PRIMARY KEY (run_id),
    CONSTRAINT logic_run_id_check CHECK (run_id ~ '^logic-[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$'),
    CONSTRAINT logic_run_engine_check CHECK (engine IN ('zen', 'reference')),
    CONSTRAINT logic_run_status_check CHECK (status IN ('running', 'ok', 'failed')),
    CONSTRAINT logic_run_fp_check CHECK (data_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT logic_run_export_check CHECK (export_sha256 IS NULL OR export_sha256 ~ '^[0-9a-f]{64}$')
);

-- 2. Features
CREATE TABLE IF NOT EXISTS feat.build (
    name             text NOT NULL,           -- 'item_facts'
    data_fingerprint text NOT NULL,
    data_end         timestamptz NOT NULL,
    rows_out         integer NOT NULL,
    built_at         timestamptz NOT NULL,
    CONSTRAINT build_pkey PRIMARY KEY (name)
);
CREATE TABLE IF NOT EXISTS feat.item_facts (
    item_id text NOT NULL, po_id text NOT NULL, supplier_id text NOT NULL, src_system text NOT NULL,
    flow_type text NOT NULL, item_type text, spend_area text, net_value_eur numeric(18,2) NOT NULL,
    quantity integer, promised_date date,
    c_at timestamptz, c_event text, po_c_at timestamptz, approval_first_at timestamptz,
    gr_first_at timestamptz, inv_first_at timestamptz,
    clear_first_at timestamptz, clear_first_ref text,
    r4_ev_at timestamptz, r4_ev_ref text, r4_ev_tsq text,
    pre2018_first_at timestamptz, future_first_at timestamptz, tied_first_at timestamptz,
    pr_id text, pr_created_at timestamptz, pr_status text,
    n_price_change integer NOT NULL DEFAULT 0,
    CONSTRAINT item_facts_pkey PRIMARY KEY (item_id)
);
CREATE INDEX IF NOT EXISTS item_facts_po_idx ON feat.item_facts (po_id);
CREATE INDEX IF NOT EXISTS item_facts_supplier_idx ON feat.item_facts (supplier_id);
CREATE TABLE IF NOT EXISTS feat.supplier_risk (
    as_of         timestamptz NOT NULL,
    supplier_id   text NOT NULL,
    run_id        text NOT NULL,
    version       text NOT NULL,
    score         numeric(5,2) NOT NULL,
    band          text NOT NULL,
    contributions jsonb NOT NULL,             -- {factor: "8.00"}; sums to score
    inputs        jsonb NOT NULL,             -- {factor: {"e":, "n":, "m":, "r":, "score":}}
    CONSTRAINT supplier_risk_pkey PRIMARY KEY (as_of, supplier_id),
    CONSTRAINT supplier_risk_score_check CHECK (score >= 0 AND score <= 100),
    CONSTRAINT supplier_risk_band_check CHECK (band IN ('GREEN', 'AMBER', 'RED'))
);
CREATE TABLE IF NOT EXISTS feat.conformance_violation (
    item_id  text NOT NULL, check_id text NOT NULL, as_of timestamptz NOT NULL, run_id text NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT conformance_violation_pkey PRIMARY KEY (item_id, check_id),
    CONSTRAINT conformance_violation_check_check CHECK (check_id IN ('D1','D2','D3','D4','D5','D6','D7'))
);
CREATE TABLE IF NOT EXISTS feat.lead_time_pred (
    item_id text NOT NULL, model_version text NOT NULL, as_of timestamptz NOT NULL, run_id text NOT NULL,
    p50_days numeric(8,2) NOT NULL, p90_days numeric(8,2) NOT NULL, promised_date date,
    predicted_late boolean,
    CONSTRAINT lead_time_pred_pkey PRIMARY KEY (item_id)
);
-- Catalog for every column of the tables above and of ops.exception_detail (L20).
CREATE TABLE IF NOT EXISTS feat.property (
    table_name       text NOT NULL,           -- 'feat.item_facts'
    column_name      text NOT NULL,
    datatype         text NOT NULL,
    provenance_class text NOT NULL,
    transform_ref    text NOT NULL,
    CONSTRAINT property_pkey PRIMARY KEY (table_name, column_name),
    CONSTRAINT property_class_check CHECK (provenance_class IN ('observed', 'derived', 'assigned_for_teaching', 'synthetic'))
);

-- 3. Exception evidence and history
CREATE TABLE IF NOT EXISTS ops.exception_detail (
    exception_id        text NOT NULL,
    rule_id             text NOT NULL,
    rule_version        text NOT NULL,
    subject_type        text NOT NULL,
    subject_key         text NOT NULL,
    item_id             text,
    po_id               text,
    supplier_id         text,
    reason              text NOT NULL,
    features            jsonb NOT NULL,
    feature_classes     jsonb NOT NULL,
    evidence            jsonb NOT NULL,
    features_sha256     text NOT NULL,
    relies_on_synthetic boolean NOT NULL,
    evidence_at         timestamptz,
    recommended_action  text,
    recommended_target  text,
    priority            numeric(20,4) NOT NULL DEFAULT 0,
    first_fired_as_of   timestamptz NOT NULL,
    last_fired_as_of    timestamptz NOT NULL,
    resolved_as_of      timestamptz,
    resolved_by         text,
    last_run_id         text NOT NULL,
    CONSTRAINT exception_detail_pkey PRIMARY KEY (exception_id),
    CONSTRAINT exception_detail_exception_fk FOREIGN KEY (exception_id) REFERENCES ont.exception (id),
    CONSTRAINT exception_detail_run_fk FOREIGN KEY (last_run_id) REFERENCES ops.logic_run (run_id),
    CONSTRAINT exception_detail_subject_check CHECK (subject_type IN ('invoice', 'po_item', 'purchase_order')),
    CONSTRAINT exception_detail_sha_check CHECK (features_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT exception_detail_resolved_by_check CHECK (resolved_by IS NULL OR resolved_by IN ('engine', 'user')),
    CONSTRAINT exception_detail_action_check CHECK (recommended_action IS NULL OR recommended_action IN
        ('HoldInvoice', 'OpenSupplierQuery', 'ApprovePurchaseOrder'))
);
CREATE INDEX IF NOT EXISTS exception_detail_po_idx ON ops.exception_detail (po_id);
CREATE INDEX IF NOT EXISTS exception_detail_item_idx ON ops.exception_detail (item_id);
CREATE INDEX IF NOT EXISTS exception_detail_supplier_idx ON ops.exception_detail (supplier_id);
CREATE INDEX IF NOT EXISTS exception_detail_rule_idx ON ops.exception_detail (rule_id);
CREATE TABLE IF NOT EXISTS ops.exception_event (       -- append-only
    exception_id      text NOT NULL,
    run_id            text NOT NULL,
    kind              text NOT NULL,
    as_of             timestamptz NOT NULL,
    status            text NOT NULL,
    severity          text NOT NULL,
    value_at_risk_eur numeric(18,2),
    features_sha256   text NOT NULL,
    CONSTRAINT exception_event_pkey PRIMARY KEY (exception_id, run_id),
    CONSTRAINT exception_event_kind_check CHECK (kind IN ('OPENED', 'UPDATED', 'RESOLVED', 'REOPENED')),
    CONSTRAINT exception_event_run_fk FOREIGN KEY (run_id) REFERENCES ops.logic_run (run_id)
);

INSERT INTO feat.property (table_name, column_name, datatype, provenance_class, transform_ref)
SELECT t.tbl, a.attname, format_type(a.atttypid, a.atttypmod), 'derived', t.transform_ref
FROM (VALUES
    ('feat.build', 'ct_logic.features'),
    ('feat.item_facts', 'ct_logic.features'),
    ('feat.supplier_risk', 'ct_logic.risk'),
    ('feat.conformance_violation', 'ct_logic.declare'),
    ('feat.lead_time_pred', 'ct_logic.leadtime.model'),
    ('ops.exception_detail', 'ct_logic.exceptions')
) AS t(tbl, transform_ref)
JOIN pg_attribute a ON a.attrelid = to_regclass(t.tbl)::oid AND a.attnum > 0 AND NOT a.attisdropped
ON CONFLICT (table_name, column_name) DO UPDATE SET
    datatype = EXCLUDED.datatype,
    provenance_class = EXCLUDED.provenance_class,
    transform_ref = EXCLUDED.transform_ref;

-- 4. Inbox (DESIGN §6, §8): one row per PO with OPEN or ASSIGNED exceptions; refreshed each run.
CREATE MATERIALIZED VIEW IF NOT EXISTS ops.inbox_po AS
SELECT d.po_id,
       count(*)                                                            AS n_open,
       max(CASE e.severity WHEN 'HIGH' THEN 3 WHEN 'MEDIUM' THEN 2 ELSE 1 END) AS max_severity_rank,
       sum(coalesce(e.value_at_risk_eur, 0))                               AS value_at_risk_eur,
       sum(d.priority)                                                     AS group_priority,
       array_agg(DISTINCT e.rule_id ORDER BY e.rule_id)                    AS rules,
       min(d.evidence_at)                                                  AS oldest_evidence_at
FROM ont.exception e JOIN ops.exception_detail d ON d.exception_id = e.id
WHERE e.status IN ('OPEN', 'ASSIGNED') AND d.po_id IS NOT NULL
GROUP BY d.po_id
WITH NO DATA;
CREATE UNIQUE INDEX IF NOT EXISTS inbox_po_pkey ON ops.inbox_po (po_id);
CREATE INDEX IF NOT EXISTS inbox_po_rank_idx ON ops.inbox_po (group_priority DESC, po_id);
ALTER MATERIALIZED VIEW ops.inbox_po OWNER TO ct_logic;   -- REFRESH needs ownership

-- 5. Indexes on ont used by the features
CREATE INDEX IF NOT EXISTS invoice_supplier_posted_idx ON ont.invoice (supplier_id, posted_at);
CREATE INDEX IF NOT EXISTS process_event_activity_idx ON ont.process_event (activity);
CREATE INDEX IF NOT EXISTS event_object_item_idx ON ont.event_object (object_key) WHERE qualifier = 'item';

-- 6. Grants (no DEFAULT PRIVILEGES; a later table needs its own grant)
REVOKE ALL ON ops.clock, ops.logic_run, ops.exception_detail, ops.exception_event, feat.build,
    feat.item_facts, feat.supplier_risk, feat.conformance_violation, feat.lead_time_pred,
    feat.property FROM PUBLIC;
REVOKE ALL ON ops.inbox_po FROM PUBLIC;
GRANT USAGE ON SCHEMA ont, feat, ops TO ct_logic;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_logic;
GRANT INSERT, UPDATE ON ont.exception TO ct_logic;
GRANT UPDATE (risk_score, _ont_hash, _load_id, _loaded_at) ON ont.supplier TO ct_logic;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON feat.build, feat.item_facts, feat.conformance_violation,
    feat.lead_time_pred TO ct_logic;
GRANT SELECT, INSERT, UPDATE ON feat.supplier_risk TO ct_logic;
GRANT SELECT ON feat.property TO ct_logic;
GRANT SELECT, INSERT, UPDATE ON ops.clock, ops.logic_run, ops.exception_detail TO ct_logic;
GRANT SELECT, INSERT ON ops.exception_event TO ct_logic;
GRANT SELECT ON ops.load_run TO ct_logic;
