-- Phase 5 hardening (review fixes C2, C6, C7): the durable webhook ledger, the append-only anchors,
-- and the loader's lost write on the audit chain. Idempotent: a second run changes nothing.
-- Requires 0012 (ops.refuse_audit_change, role ct_actions, ont.action, ops.anchor).

-- 1. Durable webhook idempotency (C2) -------------------------------------------------------------

-- One row per accepted open-foundry `of_action_id`: the sha256 of its body and the action it made.
-- Written in the same transaction as the action and its outbox row (docs/API.md, 202 row).
CREATE TABLE IF NOT EXISTS ops.webhook_request (
    of_action_id text NOT NULL,
    body_sha256  text NOT NULL,
    action_id    text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT webhook_request_pkey PRIMARY KEY (of_action_id),
    CONSTRAINT webhook_request_action_fk FOREIGN KEY (action_id) REFERENCES ont.action (id),
    CONSTRAINT webhook_request_sha_check CHECK (body_sha256 ~ '^[0-9a-f]{64}$')
);

DROP TRIGGER IF EXISTS webhook_request_append_only ON ops.webhook_request;
CREATE TRIGGER webhook_request_append_only BEFORE UPDATE OR DELETE ON ops.webhook_request
    FOR EACH ROW EXECUTE FUNCTION ops.refuse_audit_change();
DROP TRIGGER IF EXISTS webhook_request_no_truncate ON ops.webhook_request;
CREATE TRIGGER webhook_request_no_truncate BEFORE TRUNCATE ON ops.webhook_request
    FOR EACH STATEMENT EXECUTE FUNCTION ops.refuse_audit_change();

-- 2. Append-only anchors (C6) ---------------------------------------------------------------------

DROP TRIGGER IF EXISTS anchor_append_only ON ops.anchor;
CREATE TRIGGER anchor_append_only BEFORE UPDATE OR DELETE ON ops.anchor
    FOR EACH ROW EXECUTE FUNCTION ops.refuse_audit_change();
DROP TRIGGER IF EXISTS anchor_no_truncate ON ops.anchor;
CREATE TRIGGER anchor_no_truncate BEFORE TRUNCATE ON ops.anchor
    FOR EACH STATEMENT EXECUTE FUNCTION ops.refuse_audit_change();

-- 3. Grants (C2, C7) ------------------------------------------------------------------------------

-- The ledger: the service role inserts and reads it, and nothing else (no UPDATE, no DELETE).
REVOKE ALL ON ops.webhook_request FROM PUBLIC;
REVOKE ALL ON ops.webhook_request FROM ct_actions;
GRANT SELECT, INSERT ON ops.webhook_request TO ct_actions;

-- The loader writes the ont tables it builds, but never the audit chain: 0007 granted it all of
-- ont, so the audit record is taken back here. ct_actions keeps its own INSERT and SELECT (0012).
REVOKE INSERT, UPDATE ON ont.audit_record FROM ct_loader;
