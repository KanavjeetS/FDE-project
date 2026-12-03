---
name: erpnext-writeback
description: How to read from and write to ERPNext v16 safely in this project (REST API, loader inside the container, holds, POs, emails, idempotency, scenario dates). Use for any code in loader/ projection or actions/.
---
# ERPNext v16 rules (verified from the version-16 source, Nov 2026)

- Auth header: `Authorization: token <api_key>:<api_secret>`. Use one service user per site; pass the human in custom field `ct_on_behalf_of`; the `ct_hooks` app checks that person's role in `validate`.
- Doc methods: `POST /api/resource/<DocType>/<name>` with `{"run_method": "<method>", ...}`, or `/api/v2/document/<DocType>/<name>/method/<method>`.
- Hold invoice: `block_invoice(hold_comment)` — omit `release_date` (it is checked against the real server date and would lapse in real days). Requires submitted, not a return, outstanding > 0. Release: `unblock_invoice()`. Both use `db_set`: no Version record, so always add a Comment.
- PO status: `erpnext.buying.doctype.purchase_order.purchase_order.update_status(status, name)` with On Hold / Closed / Submitted.
- Approve: `frappe.model.workflow.apply_workflow(doc, action)`. Authorization Rules raise hard errors; check the authority matrix first.
- Supplier email: `frappe.core.doctype.communication.email.make(..., send_email=0|1)` + ToDo via `frappe.desk.form.assign_to.add`.
- Submitted docs cannot go back to draft: undo = cancel + amend (new name `-1`) or a compensating status change.
- v16 rejects a receipt/invoice dated before its PO. Every transaction needs `set_posting_time=1` and an existing Fiscal Year. `insert()` overwrites `creation`/`owner`.
- Bulk loads: run inside the backend container (`bench --site <site> execute loader.run`), chronological order, commit every 500, use `make_purchase_receipt` / `make_purchase_invoice` mappers, drain Repost Item Valuation before snapshots.
- Idempotency: custom field `ct_action_id` (unique) on Purchase Order and Communication; look it up before any retry.
- Time: scenario timestamp in custom field `ct_scenario_ts`; real time only in the audit record.
- After any site restore: new encryption_key, regenerate API keys, reset Administrator password.
