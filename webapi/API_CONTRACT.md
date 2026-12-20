# Workbench BFF: endpoint contract (ct_webapi, Phase 6)

Status: routes fixed 19 Dec 2026 (task 6.2 to 6.5). The field names below are the contract the
frontend codes against. Extra fields may be added; a documented field is not renamed or removed.

Base: `http://127.0.0.1:${WEBAPI_PORT:-8090}`. The Vite dev and preview servers proxy `/api`.
Everything is JSON (`application/json`) except `GET /api/events` (`text/event-stream`).
Money is a string with two decimals (`"12345.67"`). Times are ISO-8601 UTC (`2026-12-19T05:10:00Z`).
Ids are the ontology keys (`po.bpi.…`, `exc.dq1.…`, `sup.bpi.…`).

## Conventions

- **Session.** Sign-in sets the cookie `ct_session` (HttpOnly, SameSite=Strict, 8 h, and `Secure`
  when `WEBAPI_COOKIE_SECURE=1`; default 0 for local http, see `webapi/README.md`). It is read
  on every `/api` call except `GET /api/users`, `POST /api/session` and `/health`.
- **Limits.** A request body over 16 KB is refused `413 PAYLOAD_TOO_LARGE`. A text parameter of an
  action over 2,000 characters is refused `422 INVALID_REQUEST` (`field: params`). The pre-check
  (per session) and sign-in (per client address) take a token from a bucket of 5 a second, burst 10,
  else `429 RATE_LIMITED`. `GET /api/events` allows 2 streams per session and 50 in total, else
  `429 TOO_MANY_STREAMS`.
- **CSRF.** Every mutating call (`POST`, `DELETE`) needs the header `X-CT-CSRF` equal to the `csrf`
  value returned by `POST /api/session` (or `GET /api/session`). Otherwise `403 CSRF_FAILED`.
- **Errors.** Every error body is `{"reason_code": "<CODE>"}`, plus `"field"` for a validation
  error (`422 INVALID_REQUEST`). Codes used:
  `UNAUTHENTICATED` 401, `UNKNOWN_PERSON` 401, `CSRF_FAILED` 403, `FORBIDDEN` 403 (admin reads need
  AP_MANAGER), `INVALID_REQUEST` 422, `INVALID_CURSOR` 422, `NOT_FOUND` 404 (with the entity
  named in `reason_code`: `EXCEPTION_NOT_FOUND`, `SUPPLIER_NOT_FOUND`, `PO_NOT_FOUND`,
  `ACTION_NOT_FOUND`), `ACTIONS_UNAVAILABLE` 502 (action service down, or a 5xx from it).
- **Action writes** (`POST /api/actions`, `POST /api/triage`, `POST /api/admin/clock`) are
  proxied. The acting user is always the session user. The browser never sees `ACTIONS_TOKEN`.

## Session and sign-in (dev sign-in, WEBAPI_AUTH=dev)

| Method and path | Auth | Request | Response |
| --- | --- | --- | --- |
| `GET /health` | none | | `{"status": "ok"}` |
| `GET /api/users` | none | | `[{"user_code": "mia.manager", "roles": ["AP_MANAGER"]}]` (enabled persons) |
| `POST /api/session` | none | `{"user_code": "mia.manager"}` | `200 {"user_code", "roles": [..], "limit_eur": "25000.00" or null, "clock_admin": bool, "csrf": "…"}` and the cookie. `401 UNKNOWN_PERSON` |
| `GET /api/session` | session | | same as `POST /api/session`. `401 UNAUTHENTICATED` |
| `DELETE /api/session` | session + CSRF | | `204`, cookie cleared |

Roles: `AP_CLERK`, `AP_MANAGER`, `BUYER`, `APPROVER` (from `ops.action_authority`).

## Inbox and exceptions

| Method and path | Auth | Response |
| --- | --- | --- |
| `GET /api/inbox?limit=50&cursor=…&rule=R1&severity=HIGH` | session | see below |
| `GET /api/inbox/{po_id}/exceptions` | session | `[ExceptionRow]` (status is live from `ont.exception`; `RESOLVED` is left out) |
| `GET /api/exceptions/{id}` | session | see below. `404 EXCEPTION_NOT_FOUND` |
| `GET /api/events` | session | SSE, see below |

`limit` is 1 to 200 (default 50). `rule` is one of `R1`…`R8`, `DQ1`. `severity` is `HIGH`, `MEDIUM`
or `LOW`, and filters on the group's max severity. `cursor` is opaque: pass back `next_cursor`.

`GET /api/inbox` response:
```json
{
  "as_of": "9999-12-31T23:59:59Z",
  "total_groups": 67705,
  "groups": [{
    "po_id": "po.bpi.…",
    "supplier": {"id": "sup.bpi.…", "name": "…", "risk_band": "GREEN|AMBER|RED|null"} ,
    "n_open": 5,
    "max_severity": "HIGH|MEDIUM|LOW",
    "value_at_risk_eur": "1234.50",
    "rules": ["R1", "R3"],
    "oldest_evidence_at": "2018-03-01T00:00:00Z",
    "age_days": 3000,
    "owners": ["ana.clerk"]
  }],
  "next_cursor": "opaque or null"
}
```
`supplier` is `null` when the PO has no supplier row. `as_of` is the clock (`ops.clock`).
`total_groups` counts the groups that match the filters. `age_days` counts from
`min(as_of, now)` to `oldest_evidence_at`. Group counts change at the next logic run (W7).

`ExceptionRow` (in `GET /api/inbox/{po_id}/exceptions`):
`{"id", "rule_id", "severity", "status": "OPEN|ASSIGNED|SNOOZED|DISMISSED", "value_at_risk_eur", "subject_type": "invoice|po_item|purchase_order", "subject_key", "invoice_id", "owner", "priority": "12.3400", "recommended_action": "HoldInvoice|OpenSupplierQuery|ApprovePurchaseOrder|null", "snoozed_until", "dismiss_label"}`

`GET /api/exceptions/{id}` response:
```json
{
  "exception": {"id", "rule_id", "rule_version", "status", "severity", "subject_key",
                "value_at_risk_eur", "invoice_id", "po_item_id", "purchase_order_id", "supplier_id",
                "owner", "snoozed_until", "dismiss_label", "note"},
  "rule": {"id": "R1", "version": "R1-1+dd07cab6", "reason": "…"},
  "features": {}, "feature_classes": {}, "evidence": {}, "relies_on_synthetic": false,
  "timeline": [{"at", "kind": "OPENED|UPDATED|RESOLVED|REOPENED|ACTION", "label", "source": "logic|action"}],
  "recommended": {"action": "HoldInvoice|null", "target_type": "Invoice|PurchaseOrder|Supplier|null",
                  "target_key": "inv.bpi.…|null", "erp_name": "ACC-PINV-…|null"},
  "actions": [{"id", "type", "state", "requester", "at"}]
}
```
`recommended.erp_name` is resolved from `ont.external_id` (system `erpnext`), `null` for a supplier.

### Triage (through the action service)

`POST /api/triage` `{"exception_id", "op": "assign|snooze|dismiss", "label"?, "until"?, "note"?}`
- `label` (dismiss only): `WITHIN_TOLERANCE`, `KNOWN_SUPPLIER_PRACTICE` or `DATA_ERROR`.
- `until` (snooze only): ISO-8601 UTC instant in the future.
- Answer `200 {"status": "executed", "action_id", "state": "EXECUTED", "reason_code": "allowed", "audit_id"}`.
  A refusal passes back as `409 {"status": "refused", "action_id", "state": "REFUSED", "reason_code", "audit_id"}`.
  Other codes: `404 EXCEPTION_NOT_FOUND`, `422 INVALID_REQUEST`, `502 ACTIONS_UNAVAILABLE`.

## Actions (hold and release, pre-check, state)

| Method and path | Auth | Request | Response |
| --- | --- | --- | --- |
| `POST /api/actions/precheck` | session + CSRF | `{"action_type", "target_key", "exception_id"?, "params"}` | `200 {"ok": bool, "reason_code": "allowed\|…", "message": "Pre-check passed" or "…"}` (writes nothing) |
| `POST /api/actions` | session + CSRF | same body | `202 {"of_action_id", "status": "accepted", "reason_code": null}` or `409 {"of_action_id", "status": "refused", "reason_code"}` |
| `GET /api/actions/{of_action_id}` | session | | `200 {"of_action_id", "action_id", "state": "REQUESTED\|ACCEPTED\|EXECUTED\|FAILED\|UNDONE", "reason"}`; `404 ACTION_NOT_FOUND` for an unknown id and for an action the user did not create (AP_MANAGER reads any) |

`action_type` is one of `HoldInvoice`, `ReleaseInvoice`, `ApprovePurchaseOrder`,
`RaisePurchaseOrder`, `OpenSupplierQuery`. The BFF fills the webhook fields itself (`target_type`,
`erp_name`, `actor_id`, `of_action_id` = `wb-<uuid4>`). `params` keys are per action (see
`docs/API.md`); unknown keys are dropped.

Hold example: `{"action_type": "HoldInvoice", "target_key": "inv.bpi.…", "exception_id": "exc.…",
"params": {"reason": "Price differs from PO"}}`. Release: `params` `{"override_reason", "exceptions_resolved"}`. The
browser may not send `second_approver_id`, `approver_id` or `draft_approved_by` on any action type (422
`INVALID_REQUEST`, `field: params.<name>`, even when null; the BFF sends None itself); see
webapi/README.md "Actions". Each action write carries an `Idempotency-Key` of `wb-<uuid4>` that the
BFF makes per request (triage and clock too); the action service answers a repeat with the first result.

Poll `GET /api/actions/{of_action_id}` every second until `state` is `EXECUTED`, `FAILED` or
`UNDONE`, for at most 60 s. `state` is `ACCEPTED` while the webhook is recorded but the action row is not yet written.

## Live updates (SSE)

`GET /api/events` (session). Events:
- `event: tick` with data `{"as_of", "clock_updated_at", "last_run_id", "last_run_finished_at"}`
  when the clock or the last finished logic run changes, and once on connect.
- `event: inbox` with data `{"last_run_id", "last_triage_at"}` when a run or a triage changes, and once on connect.
- a comment line `: heartbeat` every 15 s.
- at most 2 open streams per session and 50 in the process (`429 TOO_MANY_STREAMS` beyond that). The
  session cookie is checked before every poll; the stream ends when it has expired.
- `event: error` with data `{"reason_code": "DATABASE_UNAVAILABLE"}` when a poll fails; the stream ends and the client reconnects.

The UI announces changes in one `aria-live="polite"` region.

## Supplier, purchase order

| Method and path | Auth | Response |
| --- | --- | --- |
| `GET /api/suppliers/{id}` | session | see below. `404 SUPPLIER_NOT_FOUND` |
| `GET /api/purchase-orders/{id}` | session | see below. `404 PO_NOT_FOUND` |

`GET /api/suppliers/{id}`:
```json
{
  "supplier": {"id", "vendor_code", "name", "blocked_for_invoices", "rating", "payment_terms", "legal_entity_id"},
  "risk": {"score": "42.00", "band": "GREEN|AMBER|RED", "contributions": {}, "as_of"} ,
  "trend": [{"as_of", "score", "band"}],
  "legal_entity": {"card": {"id", "lei", "legal_name", "status", "jurisdiction", "reporting_exceptions"},
                   "teaching_link": true,
                   "ancestors": [{"id", "lei", "legal_name", "depth"}],
                   "children": [{"id", "lei", "legal_name", "parent_id", "depth", "parent_link_teaching": true}]},
  "open_pos": [{"id", "document_no", "status", "grand_total_eur", "erp_name"}],
  "open_invoices": [{"id", "erp_name", "status", "amount_eur", "outstanding_eur", "posted_at", "on_hold"}],
  "exceptions": [{"id", "rule_id", "severity", "status", "value_at_risk_eur", "subject_key"}],
  "emails": [{"id", "subject", "direction", "status", "sent_at"}]
}
```
`risk` is `null` when there is no score. `teaching_link` and `parent_link_teaching` are true when
the link is `assigned_for_teaching` in `ont.property` (show a "teaching link" badge).
`ancestors` run root first. `children` are a flat, path-ordered list; nest them by `parent_id`.

`GET /api/purchase-orders/{id}`:
```json
{
  "po": {"id", "document_no", "company", "status", "grand_total_eur", "order_date", "supplier_id", "erp_name"},
  "items": [{"id", "material_id", "item_type", "spend_area", "flow_type", "net_value_eur", "quantity", "unit_price_eur", "promised_date"}],
  "match": [{"item_id", "material", "po_qty", "po_value", "gr_qty", "gr_value", "inv_qty", "inv_value", "status"}],
  "process": {"flow_type", "events": [{"at", "activity", "item_id", "in_reference": true}],
              "reference": ["Create Purchase Order Item", "…"],
              "deviations": [{"item_id", "check_id": "D1…D7", "evidence": {}}]},
  "erp_links": [{"type": "Purchase Order|Purchase Receipt|Purchase Invoice", "name", "url"}]
}
```
`match.status` is `MATCHED`, `NO_INVOICE`, `NO_GOODS_RECEIPT`, `INVOICE_VALUE_DIFFERS` or `GR_VALUE_DIFFERS` or `NOT_ASSESSED` (the item has no flow).
`inv_qty` is `null` (the ontology holds no invoice quantity). `process.flow_type` is the first item's
flow. `erp_links.url` is `ERP_PUBLIC_URL/app/<doctype-slug>/<name>`, or `null` when `ERP_PUBLIC_URL` is unset.

## Admin (AP_MANAGER only; other roles get `403 FORBIDDEN`)

| Method and path | Auth | Request | Response |
| --- | --- | --- | --- |
| `GET /api/admin/clock` | AP_MANAGER | | `{"clock": {"as_of", "mode": "FROZEN\|STEPPING", "step_seconds", "updated_run_id", "updated_at"}, "runs": [{"run_id", "as_of", "engine", "status", "started_at", "finished_at", "data_fingerprint", "counts"}]}` (last 20 runs) |
| `GET /api/admin/rules` | AP_MANAGER | | `{"rules": [{"rule_id", "version", "last_run_id"}]}` (from the last 20 runs) |
| `GET /api/admin/audit?cursor=…&limit=50` | AP_MANAGER | | `{"chain_ok": bool, "first_bad": int or null, "rows": [{"id", "action_key", "created_at", "org_id", "hash", "hash_prev", "payload"}], "next_cursor"}`, newest first |
| `POST /api/admin/clock` | session + CSRF | `{"op": "freeze"\|"advance", "value"?: int 1..3650}` | same answer as triage (`200 executed`, `409 refused`). Only clock admins may write (the action service decides) |

`chain_ok` covers the whole audit chain (cached for 30 s).

## Audit of the BFF itself

The BFF writes nothing to Postgres. Every connection runs as role `ct_web` (SELECT only) in a
read-only transaction, with a 5 s statement timeout.
