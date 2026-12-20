-- Phase 6, task 6.1: the workbench (PHASE_6_PLAN W2, W4, W5). Role ct_web (the read API's role,
-- SELECT only), the triage table ops.exception_triage, and the grants the triage, clock and precheck
-- endpoints of the action service need. Idempotent: a second run changes nothing (REVOKE first, then
-- the GRANTs). Requires 0005 (ct_app), 0006 (ont), 0011 (ops.clock, feat) and 0012, 0013 (ct_actions).
-- ct_web never writes. The BFF logs in as ct_app and runs SET ROLE ct_web (ADR-15 pattern).

-- 1. Roles ---------------------------------------------------------------------------------------

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_web') THEN CREATE ROLE ct_web NOLOGIN; END IF;
END $$;
ALTER ROLE ct_web NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_web TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 2. The triage table (W4) -----------------------------------------------------------------------

-- One row per exception a person has triaged. Written with the action row, the status change and
-- the audit record, in one transaction, by the action service (ops_actions.triage). last_action_id
-- is the ont.action that made the change. Not append-only: the row is upserted.
CREATE TABLE IF NOT EXISTS ops.exception_triage (
    exception_id   text NOT NULL,
    owner          text,
    snoozed_until  timestamptz,
    dismiss_label  text,
    note           text,
    last_action_id text NOT NULL,
    updated_at     timestamptz NOT NULL,
    CONSTRAINT exception_triage_pkey PRIMARY KEY (exception_id),
    CONSTRAINT exception_triage_exception_fk FOREIGN KEY (exception_id) REFERENCES ont.exception (id),
    CONSTRAINT exception_triage_action_fk FOREIGN KEY (last_action_id) REFERENCES ont.action (id),
    CONSTRAINT exception_triage_owner_check CHECK (owner IS NULL OR owner ~ '^[a-z][a-z0-9.]*$'),
    CONSTRAINT exception_triage_label_check CHECK (dismiss_label IS NULL OR
        dismiss_label IN ('WITHIN_TOLERANCE', 'KNOWN_SUPPLIER_PRACTICE', 'DATA_ERROR')),
    CONSTRAINT exception_triage_note_check CHECK (note IS NULL OR length(note) <= 2000)
);

-- 3. Grants (REVOKE first, so a re-run puts back exactly the rights below) -----------------------

REVOKE ALL ON ops.exception_triage FROM PUBLIC;
REVOKE ALL ON ops.exception_triage FROM ct_actions, ct_web;
REVOKE ALL (status) ON ont.exception FROM ct_actions;
REVOKE ALL ON ops.clock FROM ct_actions;

REVOKE ALL ON ALL TABLES IN SCHEMA ont, feat, ops FROM ct_web;
REVOKE ALL ON ALL TABLES IN SCHEMA trainer, raw, stg FROM ct_web;
REVOKE USAGE ON SCHEMA trainer, raw, stg FROM ct_web;
REVOKE ALL (user_code, roles, limit_eur, enabled) ON ops.action_authority FROM ct_web;

-- ct_web reads: ont and feat whole, the ops tables the read API needs (PHASE_6_PLAN W2), and the
-- authority table by column only.
GRANT USAGE ON SCHEMA ont, feat, ops TO ct_web;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_web;
GRANT SELECT ON ALL TABLES IN SCHEMA feat TO ct_web;
GRANT SELECT ON ops.inbox_po, ops.exception_detail, ops.exception_event, ops.exception_triage,
    ops.clock, ops.logic_run, ops.webhook_request, ops.audit_payload TO ct_web;
GRANT SELECT (user_code, roles, limit_eur, enabled) ON ops.action_authority TO ct_web;

-- ct_actions writes the triage row, moves the exception status (that column only), and updates the
-- clock. It never deletes a triage row, cannot change any other exception column, and cannot add or
-- remove the clock row.
GRANT SELECT, INSERT, UPDATE ON ops.exception_triage TO ct_actions;
GRANT UPDATE (status) ON ont.exception TO ct_actions;
GRANT SELECT, UPDATE ON ops.clock TO ct_actions;
