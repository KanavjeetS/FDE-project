-- Durable human-decision reservation before any external action submission.
-- Existing run/feedback rows remain unchanged; apply schema before new review CLI.
ALTER TABLE ops.assistant_run DROP CONSTRAINT IF EXISTS assistant_run_status_check;
ALTER TABLE ops.assistant_run ADD CONSTRAINT assistant_run_status_check CHECK
    (status IN ('PROPOSED','BLOCKED','APPROVED','EDITED','REJECTED','DISPATCH_PENDING','DISPATCH_REFUSED'));

CREATE TABLE IF NOT EXISTS ops.assistant_dispatch (
    run_id text PRIMARY KEY REFERENCES ops.assistant_run(run_id),
    person text NOT NULL CHECK (person ~ '^[a-z][a-z0-9.]*$'),
    verdict text NOT NULL CHECK (verdict IN ('approve','edit')),
    diff text CHECK ((verdict='edit') = (diff IS NOT NULL)),
    signature text NOT NULL CHECK (signature ~ '^[0-9a-f]{64}$'),
    body jsonb NOT NULL CHECK (jsonb_typeof(body)='object'
        AND body->>'actor_id' IS NOT NULL AND body->>'actor_id'=person
        AND body->>'of_action_id' IS NOT NULL AND body->>'of_action_id'=('ai-'||run_id)
        AND body->>'action_type' IS NOT NULL
        AND body->>'action_type' IN ('HoldInvoice','ApprovePurchaseOrder','OpenSupplierQuery')),
    state text NOT NULL CHECK (state IN ('SENDING','UNCERTAIN','ACCEPTED','REFUSED')),
    attempt integer NOT NULL CHECK (attempt>=1),
    lease_until timestamptz NOT NULL,
    reason text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION ops.assistant_run_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (to_jsonb(NEW)-'status') IS DISTINCT FROM (to_jsonb(OLD)-'status') THEN
        RAISE EXCEPTION 'append-only: only run status can change';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status='PROPOSED' AND NEW.status IN ('APPROVED','EDITED','REJECTED','DISPATCH_PENDING'))
        OR (OLD.status='DISPATCH_PENDING' AND NEW.status IN ('APPROVED','EDITED','DISPATCH_REFUSED'))
    ) THEN
        RAISE EXCEPTION 'invalid assistant run status transition';
    END IF;
    IF OLD.status='PROPOSED' AND NEW.status IN ('APPROVED','EDITED')
        AND OLD.output->'proposed_action'->>'type' IN
            ('HoldInvoice','ApprovePurchaseOrder','OpenSupplierQuery') THEN
        RAISE EXCEPTION 'stateful approval requires durable dispatch reservation';
    END IF;
    IF OLD.status='DISPATCH_PENDING' AND NEW.status IS DISTINCT FROM OLD.status
        AND NOT EXISTS (
            SELECT 1 FROM ops.assistant_dispatch d WHERE d.run_id=OLD.run_id
            AND ((NEW.status IN ('APPROVED','EDITED') AND d.state='ACCEPTED')
                OR (NEW.status='DISPATCH_REFUSED' AND d.state='REFUSED'))
        ) THEN
        RAISE EXCEPTION 'terminal run status requires matching dispatch receipt';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION ops.assistant_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (to_jsonb(NEW)-ARRAY['state','attempt','lease_until','reason']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['state','attempt','lease_until','reason']) THEN
        RAISE EXCEPTION 'dispatch intent is immutable';
    END IF;
    IF OLD.state IN ('ACCEPTED','REFUSED') THEN
        RAISE EXCEPTION 'dispatch is final';
    END IF;
    IF NEW.attempt < OLD.attempt OR NEW.attempt > OLD.attempt+1 OR
        (NEW.attempt <> OLD.attempt AND NEW.state <> 'SENDING') THEN
        RAISE EXCEPTION 'invalid dispatch attempt';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS assistant_dispatch_guard ON ops.assistant_dispatch;
CREATE TRIGGER assistant_dispatch_guard BEFORE UPDATE ON ops.assistant_dispatch
    FOR EACH ROW EXECUTE FUNCTION ops.assistant_dispatch_guard();
DROP TRIGGER IF EXISTS assistant_dispatch_append_only ON ops.assistant_dispatch;
CREATE TRIGGER assistant_dispatch_append_only BEFORE DELETE ON ops.assistant_dispatch
    FOR EACH ROW EXECUTE FUNCTION ops.refuse_audit_change();
DROP TRIGGER IF EXISTS assistant_dispatch_no_truncate ON ops.assistant_dispatch;
CREATE TRIGGER assistant_dispatch_no_truncate BEFORE TRUNCATE ON ops.assistant_dispatch
    FOR EACH STATEMENT EXECUTE FUNCTION ops.refuse_audit_change();

REVOKE ALL ON ops.assistant_dispatch FROM PUBLIC,ct_assistant,ct_assistant_log;
GRANT SELECT,INSERT ON ops.assistant_dispatch TO ct_assistant_log;
GRANT UPDATE(state,attempt,lease_until,reason) ON ops.assistant_dispatch TO ct_assistant_log;
