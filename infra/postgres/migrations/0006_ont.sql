-- Phase 2, task 2.11: the ontology tables in schema ont (DESIGN.md section 4; ADR-16).
-- Applied by `make db-migrate` after 0005, in the same transaction. Idempotent: safe to run again.
--
-- 16 object types (Organization plus the 15 of the plan) as tables, one link table (event_object),
-- the crosswalk to external systems (external_id), and the grant that lets the bridge read ont:
--   ct_bridge  NOLOGIN role that reads every ont table. ct_app reaches it with SET ROLE only.
-- The pack that these tables mirror is packs/p2p/schema; tests/smoke/test_ont_live.py and
-- dataplane/tests/test_pack_parity.py check the two against each other.
--
-- Columns: every object table has id (the key, <prefix>.<source>.<natural>; OpenFGA rejects ':'), _src_system,
-- _src_record_id, _load_id, _loaded_at, _ont_hash and org_id. Organization has no org_id (it is
-- the tenant itself). Scalar columns are NOT NULL where the pack says so; the 2.11 addendum columns
-- are nullable, because other sources lack them.

-- 1. Roles ---------------------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_bridge') THEN
        CREATE ROLE ct_bridge NOLOGIN;
    END IF;
END
$$;

ALTER ROLE ct_bridge NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- 2. Tables, in dependency order -----------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ont.organization (
    id             text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    _ont_hash      text NOT NULL,
    name           text NOT NULL,
    CONSTRAINT organization_pkey PRIMARY KEY (id),
    CONSTRAINT organization_id_check CHECK (id ~ '^org\.ct\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT organization_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT organization_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT organization_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$')
);

CREATE TABLE IF NOT EXISTS ont.legal_entity (
    id                   text NOT NULL,
    _src_system          text NOT NULL,
    _src_record_id       text NOT NULL,
    _load_id             text NOT NULL,
    _loaded_at           timestamptz NOT NULL,
    _ont_hash            text NOT NULL,
    org_id               text NOT NULL,
    lei                  text NOT NULL,
    legal_name           text NOT NULL,
    status               text NOT NULL,
    jurisdiction         text,
    reporting_exceptions text,
    parent_id            text,
    CONSTRAINT legal_entity_pkey PRIMARY KEY (id),
    CONSTRAINT legal_entity_id_check CHECK (id ~ '^le\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT legal_entity_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT legal_entity_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT legal_entity_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT legal_entity_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT legal_entity_lei_check CHECK (lei ~ '^[A-Z0-9]{18}[0-9]{2}$'),
    CONSTRAINT legal_entity_status_check CHECK (status IN ('ISSUED', 'LAPSED', 'RETIRED', 'ANNULLED')),
    CONSTRAINT legal_entity_parent_id_fk FOREIGN KEY (parent_id) REFERENCES ont.legal_entity (id)
);

CREATE TABLE IF NOT EXISTS ont.supplier (
    id                   text NOT NULL,
    _src_system          text NOT NULL,
    _src_record_id       text NOT NULL,
    _load_id             text NOT NULL,
    _loaded_at           timestamptz NOT NULL,
    _ont_hash            text NOT NULL,
    org_id               text NOT NULL,
    vendor_code          text NOT NULL,
    name                 text NOT NULL,
    blocked_for_invoices boolean NOT NULL,
    contact_email        text,
    risk_score           numeric(18,2),
    legal_entity_id      text,
    rating               text,
    payment_terms        text,
    CONSTRAINT supplier_pkey PRIMARY KEY (id),
    CONSTRAINT supplier_id_check CHECK (id ~ '^sup\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT supplier_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT supplier_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT supplier_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT supplier_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT supplier_risk_score_check CHECK (risk_score IS NULL OR (risk_score >= 0 AND risk_score <= 100)),
    CONSTRAINT supplier_legal_entity_id_fk FOREIGN KEY (legal_entity_id) REFERENCES ont.legal_entity (id)
);

CREATE TABLE IF NOT EXISTS ont.employee (
    id                 text NOT NULL,
    _src_system        text NOT NULL,
    _src_record_id     text NOT NULL,
    _load_id           text NOT NULL,
    _loaded_at         timestamptz NOT NULL,
    _ont_hash          text NOT NULL,
    org_id             text NOT NULL,
    user_code          text NOT NULL,
    is_system_actor    boolean NOT NULL,
    approval_limit_eur numeric(18,2),
    CONSTRAINT employee_pkey PRIMARY KEY (id),
    CONSTRAINT employee_id_check CHECK (id ~ '^emp\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT employee_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT employee_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT employee_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT employee_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id)
);

CREATE TABLE IF NOT EXISTS ont.material (
    id              text NOT NULL,
    _src_system     text NOT NULL,
    _src_record_id  text NOT NULL,
    _load_id        text NOT NULL,
    _loaded_at      timestamptz NOT NULL,
    _ont_hash       text NOT NULL,
    org_id          text NOT NULL,
    spend_area_text text NOT NULL,
    item_type       text NOT NULL,
    CONSTRAINT material_pkey PRIMARY KEY (id),
    CONSTRAINT material_id_check CHECK (id ~ '^mat\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT material_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT material_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT material_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT material_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id)
);

CREATE TABLE IF NOT EXISTS ont.purchase_order (
    id              text NOT NULL,
    _src_system     text NOT NULL,
    _src_record_id  text NOT NULL,
    _load_id        text NOT NULL,
    _loaded_at      timestamptz NOT NULL,
    _ont_hash       text NOT NULL,
    org_id          text NOT NULL,
    document_no     text NOT NULL,
    company         text NOT NULL,
    doc_type        text NOT NULL,
    status          text NOT NULL,
    grand_total_eur numeric(18,2) NOT NULL,
    requested_by_id text,
    erp_name        text,
    supplier_id     text NOT NULL,
    created_by_id   text,
    approved_by_id  text,
    order_date      date,
    CONSTRAINT purchase_order_pkey PRIMARY KEY (id),
    CONSTRAINT purchase_order_id_check CHECK (id ~ '^po\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT purchase_order_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT purchase_order_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT purchase_order_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT purchase_order_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT purchase_order_status_check CHECK (status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'ON_HOLD', 'CLOSED', 'CANCELLED')),
    CONSTRAINT purchase_order_erp_name_key UNIQUE (erp_name),
    CONSTRAINT purchase_order_supplier_id_fk FOREIGN KEY (supplier_id) REFERENCES ont.supplier (id),
    CONSTRAINT purchase_order_created_by_id_fk FOREIGN KEY (created_by_id) REFERENCES ont.employee (id),
    CONSTRAINT purchase_order_approved_by_id_fk FOREIGN KEY (approved_by_id) REFERENCES ont.employee (id)
);

CREATE TABLE IF NOT EXISTS ont.po_item (
    id                text NOT NULL,
    _src_system       text NOT NULL,
    _src_record_id    text NOT NULL,
    _load_id          text NOT NULL,
    _loaded_at        timestamptz NOT NULL,
    _ont_hash         text NOT NULL,
    org_id            text NOT NULL,
    flow_type         text NOT NULL,
    spend_area        text,
    net_value_eur     numeric(18,2) NOT NULL,
    quantity          integer,
    unit_price_eur    numeric(18,2),
    promised_date     date,
    purchase_order_id text NOT NULL,
    material_id       text,
    CONSTRAINT po_item_pkey PRIMARY KEY (id),
    CONSTRAINT po_item_id_check CHECK (id ~ '^poi\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT po_item_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT po_item_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT po_item_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT po_item_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT po_item_flow_type_check CHECK (flow_type IN ('THREE_WAY_INV_AFTER_GR', 'THREE_WAY_INV_BEFORE_GR', 'TWO_WAY', 'CONSIGNMENT')),
    CONSTRAINT po_item_purchase_order_id_fk FOREIGN KEY (purchase_order_id) REFERENCES ont.purchase_order (id),
    CONSTRAINT po_item_material_id_fk FOREIGN KEY (material_id) REFERENCES ont.material (id)
);

-- A rejected requisition has no order item, so po_item_id is nullable; it stays UNIQUE.
CREATE TABLE IF NOT EXISTS ont.purchase_requisition (
    id               text NOT NULL,
    _src_system      text NOT NULL,
    _src_record_id   text NOT NULL,
    _load_id         text NOT NULL,
    _loaded_at       timestamptz NOT NULL,
    _ont_hash        text NOT NULL,
    org_id           text NOT NULL,
    created_at       timestamptz NOT NULL,
    po_item_id       text,
    total_amount_eur numeric(18,2),
    priority         text,
    department       text,
    status           text,
    purchase_order_id text,
    CONSTRAINT purchase_requisition_pkey PRIMARY KEY (id),
    CONSTRAINT purchase_requisition_id_check CHECK (id ~ '^pr\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT purchase_requisition_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT purchase_requisition_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT purchase_requisition_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT purchase_requisition_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT purchase_requisition_po_item_id_key UNIQUE (po_item_id),
    CONSTRAINT purchase_requisition_po_item_id_fk FOREIGN KEY (po_item_id) REFERENCES ont.po_item (id),
    CONSTRAINT purchase_requisition_total_amount_eur_check CHECK (total_amount_eur IS NULL OR total_amount_eur >= 0),
    CONSTRAINT purchase_requisition_status_check CHECK (status IN ('CREATED', 'APPROVED', 'REJECTED')),
    CONSTRAINT purchase_requisition_purchase_order_id_fk FOREIGN KEY (purchase_order_id) REFERENCES ont.purchase_order (id)
);

CREATE TABLE IF NOT EXISTS ont.goods_receipt (
    id             text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    _ont_hash      text NOT NULL,
    org_id         text NOT NULL,
    posted_at      timestamptz NOT NULL,
    quantity       integer,
    value_eur      numeric(18,2),
    erp_name       text,
    "condition"    text,
    po_item_id     text NOT NULL,
    CONSTRAINT goods_receipt_pkey PRIMARY KEY (id),
    CONSTRAINT goods_receipt_id_check CHECK (id ~ '^gr\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT goods_receipt_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT goods_receipt_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT goods_receipt_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT goods_receipt_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT goods_receipt_erp_name_key UNIQUE (erp_name),
    CONSTRAINT goods_receipt_po_item_id_fk FOREIGN KEY (po_item_id) REFERENCES ont.po_item (id)
);

CREATE TABLE IF NOT EXISTS ont.invoice (
    id                  text NOT NULL,
    _src_system         text NOT NULL,
    _src_record_id      text NOT NULL,
    _load_id            text NOT NULL,
    _loaded_at          timestamptz NOT NULL,
    _ont_hash           text NOT NULL,
    org_id              text NOT NULL,
    erp_name            text,
    supplier_invoice_no text,
    amount_eur          numeric(18,2) NOT NULL,
    outstanding_eur     numeric(18,2) NOT NULL,
    status              text NOT NULL,
    is_return           boolean NOT NULL,
    on_hold             boolean NOT NULL,
    hold_comment        text,
    posted_at           timestamptz NOT NULL,
    due_date            date,
    po_item_id          text NOT NULL,
    supplier_id         text NOT NULL,
    CONSTRAINT invoice_pkey PRIMARY KEY (id),
    CONSTRAINT invoice_id_check CHECK (id ~ '^inv\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT invoice_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT invoice_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT invoice_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT invoice_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT invoice_erp_name_key UNIQUE (erp_name),
    CONSTRAINT invoice_status_check CHECK (status IN ('DRAFT', 'SUBMITTED', 'PAID', 'CANCELLED')),
    CONSTRAINT invoice_paid_is_settled_check CHECK (status <> 'PAID' OR outstanding_eur = 0),
    CONSTRAINT invoice_hold_has_comment_check CHECK (NOT on_hold OR hold_comment IS NOT NULL),
    CONSTRAINT invoice_po_item_id_fk FOREIGN KEY (po_item_id) REFERENCES ont.po_item (id),
    CONSTRAINT invoice_supplier_id_fk FOREIGN KEY (supplier_id) REFERENCES ont.supplier (id)
);

CREATE TABLE IF NOT EXISTS ont.payment (
    id             text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    _ont_hash      text NOT NULL,
    org_id         text NOT NULL,
    cleared_at     timestamptz NOT NULL,
    amount_eur     numeric(18,2) NOT NULL,
    payment_method text,
    invoice_id     text NOT NULL,
    CONSTRAINT payment_pkey PRIMARY KEY (id),
    CONSTRAINT payment_id_check CHECK (id ~ '^pay\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT payment_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT payment_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT payment_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT payment_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT payment_invoice_id_fk FOREIGN KEY (invoice_id) REFERENCES ont.invoice (id)
);

CREATE TABLE IF NOT EXISTS ont.email (
    id             text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    _ont_hash      text NOT NULL,
    org_id         text NOT NULL,
    message_id     text NOT NULL,
    subject        text,
    sent_at        timestamptz,
    direction      text NOT NULL,
    status         text NOT NULL,
    supplier_id    text,
    CONSTRAINT email_pkey PRIMARY KEY (id),
    CONSTRAINT email_id_check CHECK (id ~ '^eml\.[a-z0-9]+\.[a-f0-9]{32}$' AND length(id) <= 200),
    CONSTRAINT email_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT email_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT email_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT email_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT email_direction_check CHECK (direction IN ('INBOUND', 'OUTBOUND')),
    CONSTRAINT email_status_check CHECK (status IN ('QUEUED', 'SENT', 'RECEIVED', 'FAILED')),
    CONSTRAINT email_supplier_id_fk FOREIGN KEY (supplier_id) REFERENCES ont.supplier (id)
);

CREATE TABLE IF NOT EXISTS ont.process_event (
    id              text NOT NULL,
    _src_system     text NOT NULL,
    _src_record_id  text NOT NULL,
    _load_id        text NOT NULL,
    _loaded_at      timestamptz NOT NULL,
    _ont_hash       text NOT NULL,
    org_id          text NOT NULL,
    activity        text NOT NULL,
    occurred_at     timestamptz NOT NULL,
    recorded_at     timestamptz NOT NULL,
    ts_quality      text NOT NULL,
    cost_center     text,
    performed_by_id text,
    CONSTRAINT process_event_pkey PRIMARY KEY (id),
    CONSTRAINT process_event_id_check CHECK (id ~ '^evt\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT process_event_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT process_event_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT process_event_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT process_event_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT process_event_ts_quality_check CHECK (ts_quality IN ('OK', 'PRE_2018', 'FUTURE', 'TIED')),
    CONSTRAINT process_event_performed_by_id_fk FOREIGN KEY (performed_by_id) REFERENCES ont.employee (id)
);

-- The OCEL link table (DESIGN.md:141): an event touches an object. object_key is polymorphic, so it
-- has no foreign key; the Touches link maps only the poi rows (the PoItem objects).
CREATE TABLE IF NOT EXISTS ont.event_object (
    event_id       text NOT NULL,
    object_key     text NOT NULL,
    qualifier      text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    CONSTRAINT event_object_pkey PRIMARY KEY (event_id, object_key, qualifier),
    CONSTRAINT event_object_event_id_fk FOREIGN KEY (event_id) REFERENCES ont.process_event (id),
    CONSTRAINT event_object_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$')
);

CREATE TABLE IF NOT EXISTS ont.exception (
    id                text NOT NULL,
    _src_system       text NOT NULL,
    _src_record_id    text NOT NULL,
    _load_id          text NOT NULL,
    _loaded_at        timestamptz NOT NULL,
    _ont_hash         text NOT NULL,
    org_id            text NOT NULL,
    rule_id           text NOT NULL,
    rule_version      text NOT NULL,
    status            text NOT NULL,
    severity          text NOT NULL,
    subject_key       text NOT NULL,
    value_at_risk_eur numeric(18,2),
    invoice_id        text,
    po_item_id        text,
    purchase_order_id text,
    supplier_id       text,
    CONSTRAINT exception_pkey PRIMARY KEY (id),
    CONSTRAINT exception_id_check CHECK (id ~ '^exc\.[a-z0-9]+\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT exception_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT exception_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT exception_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT exception_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT exception_rule_id_check CHECK (rule_id IN ('R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7', 'R8', 'DQ1')),
    CONSTRAINT exception_status_check CHECK (status IN ('OPEN', 'ASSIGNED', 'SNOOZED', 'DISMISSED', 'RESOLVED')),
    CONSTRAINT exception_severity_check CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH')),
    CONSTRAINT exception_one_subject_check CHECK (num_nonnulls(invoice_id, po_item_id, purchase_order_id, supplier_id) = 1),
    CONSTRAINT exception_invoice_id_fk FOREIGN KEY (invoice_id) REFERENCES ont.invoice (id),
    CONSTRAINT exception_po_item_id_fk FOREIGN KEY (po_item_id) REFERENCES ont.po_item (id),
    CONSTRAINT exception_purchase_order_id_fk FOREIGN KEY (purchase_order_id) REFERENCES ont.purchase_order (id),
    CONSTRAINT exception_supplier_id_fk FOREIGN KEY (supplier_id) REFERENCES ont.supplier (id)
);

CREATE TABLE IF NOT EXISTS ont.action (
    id                text NOT NULL,
    _src_system       text NOT NULL,
    _src_record_id    text NOT NULL,
    _load_id          text NOT NULL,
    _loaded_at        timestamptz NOT NULL,
    _ont_hash         text NOT NULL,
    org_id            text NOT NULL,
    action_type       text NOT NULL,
    state             text NOT NULL,
    requester_id      text NOT NULL,
    approver_id       text,
    ai_assisted       boolean NOT NULL,
    of_action_id      text,
    target_key        text NOT NULL,
    reason            text,
    exception_id      text,
    invoice_id        text,
    purchase_order_id text,
    CONSTRAINT action_pkey PRIMARY KEY (id),
    CONSTRAINT action_id_check CHECK (id ~ '^act\.ct\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT action_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT action_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT action_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT action_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT action_state_check CHECK (state IN ('REQUESTED', 'ACCEPTED', 'REFUSED', 'EXECUTED', 'FAILED', 'UNDONE')),
    CONSTRAINT action_exception_id_fk FOREIGN KEY (exception_id) REFERENCES ont.exception (id),
    CONSTRAINT action_invoice_id_fk FOREIGN KEY (invoice_id) REFERENCES ont.invoice (id),
    CONSTRAINT action_purchase_order_id_fk FOREIGN KEY (purchase_order_id) REFERENCES ont.purchase_order (id)
);

CREATE TABLE IF NOT EXISTS ont.audit_record (
    id             text NOT NULL,
    _src_system    text NOT NULL,
    _src_record_id text NOT NULL,
    _load_id       text NOT NULL,
    _loaded_at     timestamptz NOT NULL,
    _ont_hash      text NOT NULL,
    org_id         text NOT NULL,
    hash_prev      text,
    hash           text NOT NULL,
    created_at     timestamptz NOT NULL,
    action_key     text NOT NULL,
    CONSTRAINT audit_record_pkey PRIMARY KEY (id),
    CONSTRAINT audit_record_id_check CHECK (id ~ '^aud\.ct\.[A-Za-z0-9._@-]+$' AND length(id) <= 200),
    CONSTRAINT audit_record_src_system_check CHECK (_src_system ~ '^[a-z][a-z0-9_]*$'),
    CONSTRAINT audit_record_src_key UNIQUE (_src_system, _src_record_id),
    CONSTRAINT audit_record_ont_hash_check CHECK (_ont_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT audit_record_org_id_fk FOREIGN KEY (org_id) REFERENCES ont.organization (id),
    CONSTRAINT audit_record_action_key_fk FOREIGN KEY (action_key) REFERENCES ont.action (id)
);

-- The crosswalk to the systems the objects came from (DESIGN.md:119). object_key is polymorphic.
CREATE TABLE IF NOT EXISTS ont.external_id (
    object_key    text NOT NULL,
    object_type   text NOT NULL,
    system        text NOT NULL,
    external_type text NOT NULL,
    external_name text NOT NULL,
    _load_id      text NOT NULL,
    _loaded_at    timestamptz NOT NULL,
    CONSTRAINT external_id_pkey PRIMARY KEY (system, external_type, external_name),
    CONSTRAINT external_id_object_key_key UNIQUE (object_key, system, external_type),
    CONSTRAINT external_id_object_key_check CHECK (split_part(object_key, '.', 1) IN (
        'org', 'sup', 'le', 'pr', 'po', 'poi', 'gr', 'inv', 'pay', 'mat', 'emp', 'eml', 'evt', 'exc', 'act', 'aud')),
    CONSTRAINT external_id_system_check CHECK (system ~ '^[a-z][a-z0-9_]*$')
);

-- 3. Indexes -------------------------------------------------------------------------------------
-- Every foreign key column, org_id on every table that has it, _load_id on every table, and the two
-- polymorphic key columns. Primary keys give the bridge's keyset paging.

CREATE INDEX IF NOT EXISTS legal_entity_org_id_idx ON ont.legal_entity (org_id);
CREATE INDEX IF NOT EXISTS legal_entity_parent_id_idx ON ont.legal_entity (parent_id);
CREATE INDEX IF NOT EXISTS legal_entity_load_id_idx ON ont.legal_entity (_load_id);
CREATE INDEX IF NOT EXISTS supplier_org_id_idx ON ont.supplier (org_id);
CREATE INDEX IF NOT EXISTS supplier_legal_entity_id_idx ON ont.supplier (legal_entity_id);
CREATE INDEX IF NOT EXISTS supplier_load_id_idx ON ont.supplier (_load_id);
CREATE INDEX IF NOT EXISTS employee_org_id_idx ON ont.employee (org_id);
CREATE INDEX IF NOT EXISTS employee_load_id_idx ON ont.employee (_load_id);
CREATE INDEX IF NOT EXISTS material_org_id_idx ON ont.material (org_id);
CREATE INDEX IF NOT EXISTS material_load_id_idx ON ont.material (_load_id);
CREATE INDEX IF NOT EXISTS purchase_order_org_id_idx ON ont.purchase_order (org_id);
CREATE INDEX IF NOT EXISTS purchase_order_supplier_id_idx ON ont.purchase_order (supplier_id);
CREATE INDEX IF NOT EXISTS purchase_order_created_by_id_idx ON ont.purchase_order (created_by_id);
CREATE INDEX IF NOT EXISTS purchase_order_approved_by_id_idx ON ont.purchase_order (approved_by_id);
CREATE INDEX IF NOT EXISTS purchase_order_load_id_idx ON ont.purchase_order (_load_id);
CREATE INDEX IF NOT EXISTS po_item_org_id_idx ON ont.po_item (org_id);
CREATE INDEX IF NOT EXISTS po_item_purchase_order_id_idx ON ont.po_item (purchase_order_id);
CREATE INDEX IF NOT EXISTS po_item_material_id_idx ON ont.po_item (material_id);
CREATE INDEX IF NOT EXISTS po_item_load_id_idx ON ont.po_item (_load_id);
CREATE INDEX IF NOT EXISTS purchase_requisition_org_id_idx ON ont.purchase_requisition (org_id);
CREATE INDEX IF NOT EXISTS purchase_requisition_purchase_order_id_idx ON ont.purchase_requisition (purchase_order_id);
CREATE INDEX IF NOT EXISTS purchase_requisition_load_id_idx ON ont.purchase_requisition (_load_id);
CREATE INDEX IF NOT EXISTS goods_receipt_org_id_idx ON ont.goods_receipt (org_id);
CREATE INDEX IF NOT EXISTS goods_receipt_po_item_id_idx ON ont.goods_receipt (po_item_id);
CREATE INDEX IF NOT EXISTS goods_receipt_load_id_idx ON ont.goods_receipt (_load_id);
CREATE INDEX IF NOT EXISTS invoice_org_id_idx ON ont.invoice (org_id);
CREATE INDEX IF NOT EXISTS invoice_po_item_id_idx ON ont.invoice (po_item_id);
CREATE INDEX IF NOT EXISTS invoice_supplier_id_idx ON ont.invoice (supplier_id);
CREATE INDEX IF NOT EXISTS invoice_load_id_idx ON ont.invoice (_load_id);
CREATE INDEX IF NOT EXISTS payment_org_id_idx ON ont.payment (org_id);
CREATE INDEX IF NOT EXISTS payment_invoice_id_idx ON ont.payment (invoice_id);
CREATE INDEX IF NOT EXISTS payment_load_id_idx ON ont.payment (_load_id);
CREATE INDEX IF NOT EXISTS email_org_id_idx ON ont.email (org_id);
CREATE INDEX IF NOT EXISTS email_supplier_id_idx ON ont.email (supplier_id);
CREATE INDEX IF NOT EXISTS email_load_id_idx ON ont.email (_load_id);
CREATE INDEX IF NOT EXISTS process_event_org_id_idx ON ont.process_event (org_id);
CREATE INDEX IF NOT EXISTS process_event_performed_by_id_idx ON ont.process_event (performed_by_id);
CREATE INDEX IF NOT EXISTS process_event_load_id_idx ON ont.process_event (_load_id);
CREATE INDEX IF NOT EXISTS event_object_object_key_idx ON ont.event_object (object_key);
CREATE INDEX IF NOT EXISTS event_object_load_id_idx ON ont.event_object (_load_id);
CREATE INDEX IF NOT EXISTS exception_org_id_idx ON ont.exception (org_id);
CREATE INDEX IF NOT EXISTS exception_invoice_id_idx ON ont.exception (invoice_id);
CREATE INDEX IF NOT EXISTS exception_po_item_id_idx ON ont.exception (po_item_id);
CREATE INDEX IF NOT EXISTS exception_purchase_order_id_idx ON ont.exception (purchase_order_id);
CREATE INDEX IF NOT EXISTS exception_supplier_id_idx ON ont.exception (supplier_id);
CREATE INDEX IF NOT EXISTS exception_load_id_idx ON ont.exception (_load_id);
CREATE INDEX IF NOT EXISTS action_org_id_idx ON ont.action (org_id);
CREATE INDEX IF NOT EXISTS action_exception_id_idx ON ont.action (exception_id);
CREATE INDEX IF NOT EXISTS action_invoice_id_idx ON ont.action (invoice_id);
CREATE INDEX IF NOT EXISTS action_purchase_order_id_idx ON ont.action (purchase_order_id);
CREATE INDEX IF NOT EXISTS action_load_id_idx ON ont.action (_load_id);
CREATE INDEX IF NOT EXISTS audit_record_org_id_idx ON ont.audit_record (org_id);
CREATE INDEX IF NOT EXISTS audit_record_action_key_idx ON ont.audit_record (action_key);
CREATE INDEX IF NOT EXISTS audit_record_load_id_idx ON ont.audit_record (_load_id);
CREATE INDEX IF NOT EXISTS external_id_object_key_idx ON ont.external_id (object_key);
CREATE INDEX IF NOT EXISTS external_id_load_id_idx ON ont.external_id (_load_id);
CREATE INDEX IF NOT EXISTS organization_load_id_idx ON ont.organization (_load_id);

-- 4. Catalog ------------------------------------------------------------------------------------
-- One ont.property row per column of every ont table except property (tests/smoke/test_catalog_live.py).
-- One INSERT with a row per column: the common columns of each table first, then the type-specific
-- columns. source_system is the key source of the table: bpi, gleif, enron or ct (the Phase 3
-- loader's source). transform_ref is set only on _ont_hash; source_field is NULL everywhere.

INSERT INTO ont.property (object_type, name, datatype, provenance_class, source_system, source_field, transform_ref) VALUES
    -- the seven common columns of each object table (the key source of the table decides source_system)
    ('organization', 'id', 'ID', 'derived', 'ct', NULL, NULL),
    ('organization', '_src_system', 'String', 'observed', 'ct', NULL, NULL),
    ('organization', '_src_record_id', 'String', 'observed', 'ct', NULL, NULL),
    ('organization', '_load_id', 'String', 'derived', 'ct', NULL, NULL),
    ('organization', '_loaded_at', 'DateTime', 'derived', 'ct', NULL, NULL),
    ('organization', '_ont_hash', 'String', 'derived', 'ct', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('legal_entity', 'id', 'ID', 'derived', 'gleif', NULL, NULL),
    ('legal_entity', 'org_id', 'ID', 'derived', 'gleif', NULL, NULL),
    ('legal_entity', '_src_system', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', '_src_record_id', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', '_load_id', 'String', 'derived', 'gleif', NULL, NULL),
    ('legal_entity', '_loaded_at', 'DateTime', 'derived', 'gleif', NULL, NULL),
    ('legal_entity', '_ont_hash', 'String', 'derived', 'gleif', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('supplier', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('supplier', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('supplier', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('supplier', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('supplier', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('supplier', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('supplier', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('employee', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('employee', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('employee', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('employee', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('employee', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('employee', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('employee', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('material', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('material', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('material', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('material', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('material', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('material', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('material', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('purchase_order', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('purchase_order', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('purchase_order', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('purchase_order', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('purchase_order', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('po_item', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('po_item', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('po_item', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('po_item', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('po_item', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('po_item', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('po_item', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('purchase_requisition', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('purchase_requisition', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('purchase_requisition', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('purchase_requisition', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('purchase_requisition', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('goods_receipt', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('goods_receipt', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('goods_receipt', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('goods_receipt', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('goods_receipt', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('invoice', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('invoice', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('invoice', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('invoice', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('invoice', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('invoice', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('invoice', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('payment', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('payment', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('payment', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('payment', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('payment', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('payment', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('payment', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('email', 'id', 'ID', 'derived', 'enron', NULL, NULL),
    ('email', 'org_id', 'ID', 'derived', 'enron', NULL, NULL),
    ('email', '_src_system', 'String', 'observed', 'enron', NULL, NULL),
    ('email', '_src_record_id', 'String', 'observed', 'enron', NULL, NULL),
    ('email', '_load_id', 'String', 'derived', 'enron', NULL, NULL),
    ('email', '_loaded_at', 'DateTime', 'derived', 'enron', NULL, NULL),
    ('email', '_ont_hash', 'String', 'derived', 'enron', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('process_event', 'id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('process_event', 'org_id', 'ID', 'derived', 'bpi', NULL, NULL),
    ('process_event', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('process_event', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('process_event', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('process_event', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('process_event', '_ont_hash', 'String', 'derived', 'bpi', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('exception', 'id', 'ID', 'derived', 'ct', NULL, NULL),
    ('exception', 'org_id', 'ID', 'derived', 'ct', NULL, NULL),
    ('exception', '_src_system', 'String', 'observed', 'ct', NULL, NULL),
    ('exception', '_src_record_id', 'String', 'observed', 'ct', NULL, NULL),
    ('exception', '_load_id', 'String', 'derived', 'ct', NULL, NULL),
    ('exception', '_loaded_at', 'DateTime', 'derived', 'ct', NULL, NULL),
    ('exception', '_ont_hash', 'String', 'derived', 'ct', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('action', 'id', 'ID', 'derived', 'ct', NULL, NULL),
    ('action', 'org_id', 'ID', 'derived', 'ct', NULL, NULL),
    ('action', '_src_system', 'String', 'observed', 'ct', NULL, NULL),
    ('action', '_src_record_id', 'String', 'observed', 'ct', NULL, NULL),
    ('action', '_load_id', 'String', 'derived', 'ct', NULL, NULL),
    ('action', '_loaded_at', 'DateTime', 'derived', 'ct', NULL, NULL),
    ('action', '_ont_hash', 'String', 'derived', 'ct', NULL, 'ct_dataplane.bridge.ont_hash'),
    ('audit_record', 'id', 'ID', 'derived', 'ct', NULL, NULL),
    ('audit_record', 'org_id', 'ID', 'derived', 'ct', NULL, NULL),
    ('audit_record', '_src_system', 'String', 'observed', 'ct', NULL, NULL),
    ('audit_record', '_src_record_id', 'String', 'observed', 'ct', NULL, NULL),
    ('audit_record', '_load_id', 'String', 'derived', 'ct', NULL, NULL),
    ('audit_record', '_loaded_at', 'DateTime', 'derived', 'ct', NULL, NULL),
    ('audit_record', '_ont_hash', 'String', 'derived', 'ct', NULL, 'ct_dataplane.bridge.ont_hash'),
    -- organization
    ('organization', 'name', 'String', 'derived', 'ct', NULL, NULL),
    -- legal_entity
    ('legal_entity', 'lei', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', 'legal_name', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', 'status', 'enum:LeiStatus', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', 'jurisdiction', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', 'reporting_exceptions', 'String', 'observed', 'gleif', NULL, NULL),
    ('legal_entity', 'parent_id', 'link:ChildOf', 'observed', 'gleif', NULL, NULL),
    -- supplier
    ('supplier', 'vendor_code', 'String', 'observed', 'bpi', NULL, NULL),
    ('supplier', 'name', 'String', 'synthetic', 'bpi', NULL, NULL),
    ('supplier', 'blocked_for_invoices', 'Boolean', 'observed', 'bpi', NULL, NULL),
    ('supplier', 'contact_email', 'String', 'synthetic', 'bpi', NULL, NULL),
    ('supplier', 'risk_score', 'Float', 'derived', 'bpi', NULL, NULL),
    ('supplier', 'legal_entity_id', 'link:IdentifiedAs', 'assigned_for_teaching', 'gleif', NULL, NULL),
    ('supplier', 'rating', 'String', 'derived', 'bpi', NULL, NULL),
    ('supplier', 'payment_terms', 'String', 'observed', 'bpi', NULL, NULL),
    -- employee
    ('employee', 'user_code', 'String', 'observed', 'bpi', NULL, NULL),
    ('employee', 'is_system_actor', 'Boolean', 'derived', 'bpi', NULL, NULL),
    ('employee', 'approval_limit_eur', 'Float', 'synthetic', 'bpi', NULL, NULL),
    -- material
    ('material', 'spend_area_text', 'String', 'observed', 'bpi', NULL, NULL),
    ('material', 'item_type', 'String', 'observed', 'bpi', NULL, NULL),
    -- purchase_order
    ('purchase_order', 'document_no', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'company', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'doc_type', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'status', 'enum:PoStatus', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'grand_total_eur', 'Float', 'derived', 'bpi', NULL, NULL),
    ('purchase_order', 'requested_by_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'erp_name', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'supplier_id', 'link:OrderedFrom', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'created_by_id', 'link:CreatedBy', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'approved_by_id', 'link:ApprovedBy', 'observed', 'bpi', NULL, NULL),
    ('purchase_order', 'order_date', 'Date', 'observed', 'bpi', NULL, NULL),
    -- po_item
    ('po_item', 'flow_type', 'enum:FlowType', 'observed', 'bpi', NULL, NULL),
    ('po_item', 'spend_area', 'String', 'observed', 'bpi', NULL, NULL),
    ('po_item', 'net_value_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('po_item', 'quantity', 'Int', 'synthetic', 'bpi', NULL, NULL),
    ('po_item', 'unit_price_eur', 'Float', 'synthetic', 'bpi', NULL, NULL),
    ('po_item', 'promised_date', 'Date', 'synthetic', 'bpi', NULL, NULL),
    ('po_item', 'purchase_order_id', 'link:HasItem', 'observed', 'bpi', NULL, NULL),
    ('po_item', 'material_id', 'link:OfMaterial', 'observed', 'bpi', NULL, NULL),
    -- purchase_requisition
    ('purchase_requisition', 'created_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    ('purchase_requisition', 'po_item_id', 'link:RequisitionFor', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', 'total_amount_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', 'priority', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', 'department', 'String', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', 'status', 'enum:PrStatus', 'observed', 'bpi', NULL, NULL),
    ('purchase_requisition', 'purchase_order_id', 'link:RequisitionBecomes', 'observed', 'bpi', NULL, NULL),
    -- goods_receipt
    ('goods_receipt', 'posted_at', 'DateTime', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', 'quantity', 'Int', 'synthetic', 'bpi', NULL, NULL),
    ('goods_receipt', 'value_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', 'erp_name', 'String', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', 'condition', 'String', 'observed', 'bpi', NULL, NULL),
    ('goods_receipt', 'po_item_id', 'link:ReceiptFor', 'observed', 'bpi', NULL, NULL),
    -- invoice
    ('invoice', 'erp_name', 'String', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'supplier_invoice_no', 'String', 'synthetic', 'bpi', NULL, NULL),
    ('invoice', 'amount_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'outstanding_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'status', 'enum:InvoiceStatus', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'is_return', 'Boolean', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'on_hold', 'Boolean', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'hold_comment', 'String', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'posted_at', 'DateTime', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'due_date', 'Date', 'derived', 'bpi', NULL, NULL),
    ('invoice', 'po_item_id', 'link:InvoiceFor', 'observed', 'bpi', NULL, NULL),
    ('invoice', 'supplier_id', 'link:BilledBy', 'observed', 'bpi', NULL, NULL),
    -- payment
    ('payment', 'cleared_at', 'DateTime', 'observed', 'bpi', NULL, NULL),
    ('payment', 'amount_eur', 'Float', 'observed', 'bpi', NULL, NULL),
    ('payment', 'payment_method', 'String', 'observed', 'bpi', NULL, NULL),
    ('payment', 'invoice_id', 'link:Pays', 'observed', 'bpi', NULL, NULL),
    -- email
    ('email', 'message_id', 'String', 'observed', 'enron', NULL, NULL),
    ('email', 'subject', 'String', 'observed', 'enron', NULL, NULL),
    ('email', 'sent_at', 'DateTime', 'observed', 'enron', NULL, NULL),
    ('email', 'direction', 'enum:EmailDirection', 'observed', 'enron', NULL, NULL),
    ('email', 'status', 'enum:EmailStatus', 'observed', 'enron', NULL, NULL),
    ('email', 'supplier_id', 'link:Concerns', 'observed', 'enron', NULL, NULL),
    -- process_event
    ('process_event', 'activity', 'String', 'observed', 'bpi', NULL, NULL),
    ('process_event', 'occurred_at', 'DateTime', 'observed', 'bpi', NULL, NULL),
    ('process_event', 'recorded_at', 'DateTime', 'observed', 'bpi', NULL, NULL),
    ('process_event', 'ts_quality', 'enum:TsQuality', 'derived', 'bpi', NULL, NULL),
    ('process_event', 'cost_center', 'String', 'observed', 'bpi', NULL, NULL),
    ('process_event', 'performed_by_id', 'link:PerformedBy', 'observed', 'bpi', NULL, NULL),
    -- event_object (the Touches link and its qualifier)
    ('event_object', 'event_id', 'link:Touches', 'observed', 'bpi', NULL, NULL),
    ('event_object', 'object_key', 'String', 'observed', 'bpi', NULL, NULL),
    ('event_object', 'qualifier', 'String', 'observed', 'bpi', NULL, NULL),
    ('event_object', '_src_system', 'String', 'observed', 'bpi', NULL, NULL),
    ('event_object', '_src_record_id', 'String', 'observed', 'bpi', NULL, NULL),
    ('event_object', '_load_id', 'String', 'derived', 'bpi', NULL, NULL),
    ('event_object', '_loaded_at', 'DateTime', 'derived', 'bpi', NULL, NULL),
    -- exception (computed by the logic layer)
    ('exception', 'rule_id', 'enum:RuleId', 'derived', 'ct', NULL, NULL),
    ('exception', 'rule_version', 'String', 'derived', 'ct', NULL, NULL),
    ('exception', 'status', 'enum:ExceptionStatus', 'derived', 'ct', NULL, NULL),
    ('exception', 'severity', 'enum:Severity', 'derived', 'ct', NULL, NULL),
    ('exception', 'subject_key', 'String', 'derived', 'ct', NULL, NULL),
    ('exception', 'value_at_risk_eur', 'Float', 'derived', 'ct', NULL, NULL),
    ('exception', 'invoice_id', 'link:FlagsInvoice', 'derived', 'ct', NULL, NULL),
    ('exception', 'po_item_id', 'link:FlagsPoItem', 'derived', 'ct', NULL, NULL),
    ('exception', 'purchase_order_id', 'link:FlagsPurchaseOrder', 'derived', 'ct', NULL, NULL),
    ('exception', 'supplier_id', 'link:FlagsSupplier', 'derived', 'ct', NULL, NULL),
    -- action (written by the action service)
    ('action', 'action_type', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'state', 'enum:ActionState', 'derived', 'ct', NULL, NULL),
    ('action', 'requester_id', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'approver_id', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'ai_assisted', 'Boolean', 'derived', 'ct', NULL, NULL),
    ('action', 'of_action_id', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'target_key', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'reason', 'String', 'derived', 'ct', NULL, NULL),
    ('action', 'exception_id', 'link:Resolves', 'derived', 'ct', NULL, NULL),
    ('action', 'invoice_id', 'link:ActsOnInvoice', 'derived', 'ct', NULL, NULL),
    ('action', 'purchase_order_id', 'link:ActsOnPurchaseOrder', 'derived', 'ct', NULL, NULL),
    -- audit_record
    ('audit_record', 'hash_prev', 'String', 'derived', 'ct', NULL, NULL),
    ('audit_record', 'hash', 'String', 'derived', 'ct', NULL, NULL),
    ('audit_record', 'created_at', 'DateTime', 'derived', 'ct', NULL, NULL),
    ('audit_record', 'action_key', 'link:Records', 'derived', 'ct', NULL, NULL),
    -- external_id (the crosswalk)
    ('external_id', 'object_key', 'crosswalk', 'derived', 'ct', NULL, NULL),
    ('external_id', 'object_type', 'crosswalk', 'derived', 'ct', NULL, NULL),
    ('external_id', 'system', 'crosswalk', 'observed', 'ct', NULL, NULL),
    ('external_id', 'external_type', 'crosswalk', 'observed', 'ct', NULL, NULL),
    ('external_id', 'external_name', 'crosswalk', 'observed', 'ct', NULL, NULL),
    ('external_id', '_load_id', 'crosswalk', 'derived', 'ct', NULL, NULL),
    ('external_id', '_loaded_at', 'crosswalk', 'derived', 'ct', NULL, NULL)
ON CONFLICT (object_type, name) DO UPDATE SET
    datatype = EXCLUDED.datatype,
    provenance_class = EXCLUDED.provenance_class,
    source_system = EXCLUDED.source_system,
    source_field = EXCLUDED.source_field,
    transform_ref = EXCLUDED.transform_ref;

-- 5. Grants --------------------------------------------------------------------------------------
-- ct_app has no rights on ont until it runs SET ROLE ct_bridge; ct_bridge reads, and writes nothing.
-- WITH INHERIT FALSE, SET TRUE: the membership passes no rights on, and ct_app reaches ct_bridge's
-- rights only through SET ROLE. RESET ROLE returns ct_app to the ingest rights (0005).
-- No ALTER DEFAULT PRIVILEGES: a future table needs an explicit grant in its own migration.
-- This amends ADR-15 item 1 (ADR-16, task 2.20).

REVOKE ALL ON SCHEMA ont FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA ont FROM PUBLIC;
GRANT USAGE ON SCHEMA ont TO ct_bridge;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_bridge;
GRANT ct_bridge TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 6. Row-level security ---------------------------------------------------------------------------
-- Not enabled on ont in Phase 2 (ADR-16): one tenant; per-object access is enforced by OpenFGA in
-- open-foundry, and the only reader is the bridge, which must see every row. Revisit in Phase 9.
