-- Phase 8, ADR-25: the action service keeps the ont.invoice hold in step with ERPNext.
--
-- ont is the system of record (ADR-6), and only the action service changes invoice holds, so when a
-- hold_invoice or release_invoice action reaches EXECUTED, ct_actions writes ont.invoice in the
-- same transaction as the action state and its audit record. Only worker._settle writes it (through
-- actions/src/ct_actions/hold_mirror.py). Undo goes through the same path: undoing a hold is a
-- release, and the reverse.
--
-- The write matches ERPNext: block_invoice(hold_comment) sets on_hold and hold_comment, so a hold
-- sets on_hold = true and hold_comment = the action's reason (the hold_comment check of ont.invoice,
-- NOT on_hold OR hold_comment IS NOT NULL, is then met); unblock_invoice() clears on_hold only, so a
-- release sets on_hold = false and leaves hold_comment as it is.
--
-- Column-level only. ct_actions gets UPDATE on ont.invoice (on_hold, hold_comment) and nothing else
-- on that table. Its SELECT on ont.invoice (0012) already covers erp_name and org_id, which the
-- write is scoped by, so no SELECT is added here.
--
-- Requires 0006 (ont.invoice) and 0012 (role ct_actions). Idempotent: the REVOKE takes the column
-- privileges back, so a re-run leaves exactly the one GRANT below and changes nothing else.

REVOKE ALL (on_hold, hold_comment) ON ont.invoice FROM ct_actions;
GRANT UPDATE (on_hold, hold_comment) ON ont.invoice TO ct_actions;
