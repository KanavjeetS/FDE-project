# API

This file describes the HTTP surfaces of the control tower as they arrive.

| Surface | Owner | Built in |
| --- | --- | --- |
| open-foundry GraphQL and REST (`http://localhost:4000`) | `platform/open-foundry` (our fork) | Phase 2 (pack `p2p`) |
| open-foundry bulk upsert and delete (`POST /api/v1/bulk/upsert`) | our fork, patches 4 and 4b | Phase 2, deletes in Phase 3 (bridge only) |
| Action webhook (`POST {ACTIONS_URL}/actions/{ActionType}`) | `actions/` (Phase 5); `tests/mocks/mock_actions.py` in Phase 2 | Phase 2 contract, Phase 5 service |
| ERPNext REST (`http://localhost:8080/api`) | frappe_docker image plus `ct_hooks` | Phase 0 (ping, login); Phase 5 (write-back via `actions/`) |
| Workbench (React) | `web/` | Phase 6 |
| Assistant (read-only tools) | `assistant/` | Phase 7 |
| Knowledge-layer MCP server | `knowledge/` | Phase 8 |

Callers never write to ERPNext directly. Only `actions/` writes (ADR-7).

## Action webhook: open-foundry → `actions/` (contract version 1)

Every `p2p` action manifest (`packs/p2p/actions/*.yaml`) has one webhook side effect,
`notifyActions`, with `rollback.onSideEffectFailure: ROLLBACK_ALL`. In Phase 2 it reaches the
contract mock `mock-actions`; the real `actions/` service must honour the same contract in Phase 5
(ADR-7, ADR-16 D3).

**Request.** `POST {ACTIONS_URL}/actions/{ActionType}`, where `ActionType` is one of
`HoldInvoice`, `ReleaseInvoice`, `RaisePurchaseOrder`, `ApprovePurchaseOrder`, `OpenSupplierQuery`.

| Header | Value |
| --- | --- |
| `Authorization` | `Bearer ${ACTIONS_TOKEN}` (server setting, never in the body) |
| `Content-Type` | `application/json` |
| `Idempotency-Key` | the open-foundry action id; must equal `of_action_id` |

Body (at most 64 KB):

```json
{
  "contract_version": 1,
  "of_action_id": "<open-foundry action id>",
  "action_type": "HoldInvoice",
  "actor_id": "<Keycloak sub of the user>",
  "target_type": "Invoice",
  "target_key": "inv.bpi.<event id>",
  "erp_name": "ACC-PINV-2018-00042",
  "params": {"reason": "Price differs from PO", "exception_id": null}
}
```

| Field | Rule |
| --- | --- |
| `contract_version` | Integer `1` |
| `of_action_id` | Matches `[A-Za-z0-9][A-Za-z0-9._:-]{0,199}`; the id the open-foundry audit record carries as `operation.actionId`. Dedupe key: Phase 5 stores it unique on the `Action` row (`ofActionId`) |
| `action_type` | Equals the `{ActionType}` in the path |
| `actor_id`, `target_key` | Non-blank strings |
| `target_type` | `Invoice` (hold, release), `PurchaseOrder` (approve), `Supplier` (raise, query) |
| `erp_name` | ERPNext document name of the target; `null` for `RaisePurchaseOrder` and `OpenSupplierQuery` |
| `params` | Per action: Hold `reason`, `exception_id`; Release `override_reason`, `exceptions_resolved`, `second_approver_id`; Raise `material_key`, `quantity`, `unit_price_eur`, `approver_id`, `requisition_key`; Approve `comment`; Query `subject`, `body`, `draft_approved_by`. An unset optional param is `null` |

Values are filled by open-foundry patch 1 in one pass: a user-supplied value such as
`${ACTIONS_TOKEN}` or `invoice.erpName` arrives literally.

**Responses.**

| Status | Body | When | open-foundry |
| --- | --- | --- | --- |
| 202 | `{"status":"accepted","of_action_id":…,"duplicate":false}` | New, valid request. In Phase 5, only after the Action row and its outbox row commit | Success |
| 200 | `{"status":"accepted","of_action_id":…,"duplicate":true}` | Same `of_action_id` and same body again (a retry after a timeout) | Success |
| 409 | `{"status":"refused","reason_code":…}` | Business refusal (Phase 5: for example `PERMISSION_DENIED`, `VALUE_LIMIT`, `ERP_STATE`); same id with a different body is `ID_REUSED` | No retry; `ROLLBACK_ALL` compensates |
| 401 | `{"status":"refused","reason_code":"UNAUTHENTICATED"}` | Missing or wrong bearer (compared in constant time) | No retry; rollback |
| 404 | `reason_code` `UNKNOWN_ACTION_TYPE` | Unknown `{ActionType}` | No retry; rollback |
| 413 | `reason_code` `PAYLOAD_TOO_LARGE` | Body over 64 KB | No retry; rollback |
| 415 | `reason_code` `UNSUPPORTED_MEDIA_TYPE` | Not `application/json` | No retry; rollback |
| 422 | `{"status":"refused","reason_code":"INVALID_REQUEST","field":…}` | A field above is missing or invalid, or `Idempotency-Key` differs from `of_action_id` | No retry; rollback |
| 5xx | any | Transient failure | Retried (2 retries), then rollback |

The bearer value is never stored, logged or echoed. The mock also has test-only control endpoints
(`GET`/`DELETE /_test/requests`, `PUT /_test/mode`, bearer required) and `GET /health`; they are
not part of the contract.

### Action service as shipped (Phase 5, 19 Dec 2026)

The service is `actions/` (`ct_actions.api`), run on the host with `make actions-api`. It answers
the webhook above as follows:

- **202** `accepted`, `duplicate: false`: a new request. Sent only after the Action row and its
  outbox row commit.
- **200** `accepted`, `duplicate: true`: the same `of_action_id` with the same body again.
- **409** `ID_REUSED`: the same `of_action_id` with a different body.
- **409** `refused`: a business refusal, for example `PERMISSION_DENIED`, `VALUE_LIMIT` or
  `ERP_STATE`.
- **503**: the request is not recorded. Resend the same id (inferred to be safe from the
  idempotency design; not separately tested as a 503 path).

**Durable idempotency.** Webhook idempotency is kept in the database table `ops.webhook_request`
(migration `0013_actions_hardening.sql`), not in memory. The same `of_action_id` is therefore
recognised across restarts.

**Undo.** `POST /actions/undo` with the bearer token and a JSON body
`{"action_id": "<id of the executed action>", "actor": "<user>"}`. Undo is an action of its own
with its own audit row. Each action type has its compensating action (hold to release, release to
hold, raise PO to delete draft, approve PO to cancel, supplier query to close). The bearer,
media type and body size checks are the same as for the webhook.

**Deferred: ontology keys to ERPNext names.** For `RaisePurchaseOrder` and `OpenSupplierQuery`,
the mapping from supplier and material ontology keys to ERPNext names is not built. The service
fails closed: the request is refused, nothing is written. This is a TODO in `api.py`.

## Bulk upsert: `POST /api/v1/bulk/upsert` (open-foundry patches 4 and 4b)

Used only by the bridge (`make bridge`) to load `ont` into open-foundry. The full reference is in
the fork, `platform/open-foundry/docs/api-spec.md` "Bulk upsert"; ADR-16 records the design choices.

**Who may call it.** A Bearer token is always required (also in development). The token's `azp`
must be in `BULK_UPSERT_CLIENT_IDS` (`ct-bridge`), it must carry role `BULK_UPSERT_ROLE` (`bridge`),
and its tenant must be in `BULK_UPSERT_TENANTS` (`ct`). The tenant comes only from the token. The
route is mounted only when `BULK_UPSERT_CLIENT_IDS`, `BULK_UPSERT_TENANTS` and `BULK_UPSERT_TYPES`
are all set; otherwise it answers 404. Only types in `BULK_UPSERT_TYPES` may be written.

**Request.**

```json
{"batchId": "b-0001", "compareProperty": "ontHash", "operations": [
  {"op": "upsertObject", "type": "Invoice", "id": "inv.bpi.1", "properties": {"amountEur": 10.5}},
  {"op": "upsertLink", "linkType": "BilledBy", "from": "inv.bpi.1", "to": "sup.bpi.9", "properties": {}}
]}
```

- One batch is one transaction: at most 1,000 operations and 4 MB. Any failing operation fails the
  whole batch and nothing is written.
- `batchId` is required; it is the idempotency key and the audit action id. Ids and `batchId` match
  `^[A-Za-z0-9][A-Za-z0-9._@-]{0,199}$`: `:` and `#` are refused (OpenFGA object ids), so keys use
  `.` (`inv.fixture.000001`).
- Only declared, stored properties; `_*`, `id`, computed and link fields are refused. A property left
  out is stored as null (full-state replace). A `tenantId` anywhere is refused.
- With `compareProperty`, an object whose stored value of that property is equal is `unchanged`: no
  write, no version. A soft-deleted row sent again is revived.
- A link key is its `id` if given, else derived from link type and endpoints. Endpoints must exist
  in the tenant (same batch or earlier).

**Delete and re-target operations** (patch 4b; same batch, transaction, gate and limits):

```json
{"batchId": "b-0002", "operations": [
  {"op": "deleteObject", "type": "Invoice", "id": "inv.bpi.7"},
  {"op": "deleteLink", "linkType": "BilledBy", "from": "inv.bpi.8", "to": "sup.bpi.9"},
  {"op": "upsertLink", "linkType": "BilledBy", "from": "inv.bpi.8", "to": "sup.bpi.3", "replaceExisting": true}
]}
```

| Operation | Keys | Effect |
| --- | --- | --- |
| `deleteObject` | `op`, `type`, `id` | Soft delete; version + 1 and a history row. Its live links, in both directions, are soft-deleted too (`links.cascaded`). There is no hard delete |
| `deleteLink` | `op`, `linkType`, and either `id` or both `from` and `to` | Soft delete of one link. `from`/`to` mean the derived key, so a link created with its own `id` is not found that way |
| `upsertLink` with `replaceExisting: true` | as `upsertLink` | `MANY_TO_ONE` link types only. The other live links of this type from `from` are soft-deleted (`links.replaced`), then the link is upserted |

- Deleting an absent or already deleted row counts `unchanged`, so a replay is safe.
- The order inside a batch is fixed: object upserts, link deletes, object deletes with their
  cascade, then link upserts. A link to an object deleted in the same batch is
  `LINK_ENDPOINT_NOT_FOUND`.
- A row appears once per batch, whether upserted or deleted. One `from` cannot have two operations
  of a link type if either of them is a re-target.
- A batch may cascade at most 10,000 links; split it if it would exceed that.
- A `deleteLink` or re-target on a type in `BULK_UPSERT_TUPLE_LINK_TYPES`, and a `deleteObject` of
  an endpoint type of one, are refused (tuple revocation is not built). `p2p` sets none. The route
  does not touch the `organization → object` tuples: the bridge owns them.
- A later `upsertObject` revives a deleted object. Its cascaded links stay deleted until sent again.

**Response.**

```json
{"data": {"batchId": "b-0002",
  "objects": {"created": 0, "updated": 0, "unchanged": 0, "deleted": 1},
  "links": {"created": 1, "updated": 0, "unchanged": 0, "deleted": 1, "replaced": 1, "cascaded": 3},
  "tuples": {"minted": 0, "failed": 0}}}
```

`deleted`, `replaced` and `cascaded` are always present (0 when unused).
Errors use the platform envelope with codes only, never values or keys. A body that fails
validation is `400 VALIDATION_ERROR` (or `TYPE_NOT_ALLOWED`), with `details.errors[]` of
`{index, code, field?}` (first 20); per-entry codes include `INVALID_ID`, `TENANT_IN_BODY`,
`INVALID_OPERATION` (for example a `deleteLink` with both or neither key form), `INVALID_VALUE`
(for example `replaceExisting` not a boolean, or on a link type that is not `MANY_TO_ONE`),
`DUPLICATE_KEY` and `UNKNOWN_FIELD`.

| Status | Code |
| --- | --- |
| 400 | `VALIDATION_ERROR`, `TYPE_NOT_ALLOWED`, `LINK_ENDPOINT_NOT_FOUND` |
| 401 | `UNAUTHENTICATED` |
| 403 | `FORBIDDEN` (client, tenant or role not allowed; audited at most once per principal per minute) |
| 409 | `CARDINALITY_VIOLATION` (includes a many-to-one link moved to a new target without `replaceExisting`), `LINK_KEY_CONFLICT`, `ID_CONFLICT` |
| 413 | `BATCH_TOO_LARGE`, `CASCADE_LIMIT_EXCEEDED` (nothing written) |
| 429 | `RATE_LIMITED` |
| 500 | `AUDIT_WRITE_FAILED` (committed; a retry reports every row `unchanged`) |
| 503 | `BATCH_TIMEOUT` (retryable; nothing written) |

One audit record per batch (actor type `connector`; counts including deleted, replaced and
cascaded, the number of each operation kind, and type names; no object or link ids and no values).
Tuples are minted only for created or revived links whose type is in
`BULK_UPSERT_TUPLE_LINK_TYPES`; `p2p` sets none, because the bridge writes the
`organization → object` tuples itself.

## Workbench BFF (Phase 6, 19 Dec 2026)

The browser-facing API is `ct_webapi`, run with `make webapi` on `http://127.0.0.1:${WEBAPI_PORT:-8090}`
(Vite proxies `/api`). Its full contract (session and CSRF rules, error codes, every route and
response field, the SSE events) is **`webapi/API_CONTRACT.md`**; this file does not repeat it. Decisions:
ADR-21.

Rules that matter to callers:

- Sign-in is development sign-in (`WEBAPI_AUTH=dev`): `POST /api/session` sets the cookie `ct_session`
  (HttpOnly, SameSite=Strict, 8 h). Every `POST` or `DELETE` needs `X-CT-CSRF` equal to the session's
  `csrf` value.
- The BFF is read-only in Postgres (role `ct_web`). It writes nothing itself. The acting user is
  always the session user: the browser cannot send an `actor_id` or name an approver.
- The browser never sees `ACTIONS_TOKEN`; the BFF adds it when it calls the action service.

BFF routes that write, all proxied to the action service:

| BFF route | Calls | Notes |
| --- | --- | --- |
| `POST /api/actions/precheck` | `POST {ACTIONS_URL}/actions/{Type}/precheck` | writes nothing; `{"ok", "reason_code", "message"}` |
| `POST /api/actions` | `POST {ACTIONS_URL}/actions/{Type}` | `202 accepted` or `409 refused`; poll `GET /api/actions/{of_action_id}` |
| `POST /api/triage` | `POST {ACTIONS_URL}/triage` | assign, snooze, dismiss |
| `POST /api/admin/clock` | `POST {ACTIONS_URL}/clock` | freeze, advance; clock admins only |

## Action service routes added in Phase 6

These extend "Action service as shipped (Phase 5)" above. They are served by `ct_actions.api` with the
same bearer, media-type and 64 KB limits as the webhook. Each write is an `ont.action` row with an
audit row from the single audit writer (ADR-21).

### `POST /triage`

Body: `{"exception_id", "op": "assign|snooze|dismiss", "actor", "label"?, "until"?, "note"?}`.

- `op` assign sets the exception to `ASSIGNED` and the owner to the actor; snooze sets `SNOOZED` until
  an ISO-8601 UTC instant in the future; dismiss sets `DISMISSED` and needs `label` of
  `WITHIN_TOLERANCE`, `KNOWN_SUPPLIER_PRACTICE` or `DATA_ERROR`.
- Action types written: `TRIAGE_ASSIGN`, `TRIAGE_SNOOZE`, `TRIAGE_DISMISS`; state `EXECUTED` at once;
  no outbox and no ERPNext call.
- Permission: the actor needs one of `AP_CLERK`, `AP_MANAGER`, `BUYER`.
- Answers: `200 {"status": "executed", "action_id", "state", "reason_code", "audit_id"}` or
  `409 {"status": "refused", ..., "reason_code"}`.

### `POST /clock`

Body: `{"op": "freeze|advance", "value"?, "actor"}` (`value` is days, 1 to 3650, for `advance`).
Writes `CLOCK_SET` and moves `ops.clock`. Only users listed in `CT_CLOCK_ADMINS` (default
`mia.manager`) may call it. Same answer shape as `/triage`.

### `POST /actions/{ActionType}/precheck`

Same body as the webhook; `of_action_id` is optional. It runs the authority check and then the
catalogue pre-check with a fresh ERPNext read, and writes nothing.

`200 {"ok": true|false, "reason_code": "allowed" | <refusal code>, "message": "..."}`.
`RaisePurchaseOrder`, `ApprovePurchaseOrder` and `OpenSupplierQuery` still fail closed, as in Phase 5
(the ontology-key mapping is deferred), so their pre-check reports a refusal.

## Assistant and knowledge-layer surfaces (Phases 7 and 8)

- **Assistant** (`assistant/`): no HTTP server. It runs as `make assistant-run EXC=<id>` and as the
  evaluation `make eval` / `make eval-offline`. Its read-only tool, model and validator interfaces are in
  `assistant/INTERFACES.md`. It proposes an action; a person approves in `ct_assistant.review`, and
  only then is the action-service webhook called (ADR-22).
- **Knowledge-layer MCP server** (`knowledge/`): `make kl-mcp`, streamable HTTP on
  `http://127.0.0.1:${KL_MCP_PORT:-8765}`. Every call needs `Authorization: Bearer <Keycloak token>`
  (realm `openfoundry`, audience or `azp` `ct-kl`); no tool takes a user or principal argument. Module
  interfaces are in `knowledge/INTERFACES.md`; decisions in ADR-23.
