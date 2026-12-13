# API

This file describes the HTTP surfaces of the control tower as they arrive.

| Surface | Owner | Built in |
| --- | --- | --- |
| open-foundry GraphQL and REST (`http://localhost:4000`) | `platform/open-foundry` (our fork) | Phase 2 (pack `p2p`) |
| open-foundry bulk upsert (`POST /api/v1/bulk/upsert`) | our fork, patch 4 | Phase 2 (bridge only) |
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

## Bulk upsert: `POST /api/v1/bulk/upsert` (open-foundry patch 4)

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
- No delete operation exists.

**Response.** `200 {"data":{"batchId","objects":{"created","updated","unchanged"},"links":{…},"tuples":{"minted","failed"}}}`.
Errors use the platform envelope with codes only, never values or keys:

| Status | Code |
| --- | --- |
| 400 | `VALIDATION_ERROR` (with `details.errors[]` of `{index, code, field?}`, first 20), `INVALID_ID`, `TENANT_IN_BODY`, `TYPE_NOT_ALLOWED`, `LINK_ENDPOINT_NOT_FOUND` |
| 401 | `UNAUTHENTICATED` |
| 403 | `FORBIDDEN` (client, tenant or role not allowed; audited at most once per principal per minute) |
| 409 | `CARDINALITY_VIOLATION` (includes a many-to-one link moved to a new target), `LINK_KEY_CONFLICT`, `ID_CONFLICT` |
| 413 | `BATCH_TOO_LARGE` |
| 429 | `RATE_LIMITED` |
| 500 | `AUDIT_WRITE_FAILED` (committed; a retry reports every row `unchanged`) |
| 503 | `BATCH_TIMEOUT` (retryable; nothing written) |

One audit record per batch (actor type `connector`, counts and type names, no ids or values).
Tuples are minted only for created or revived links whose type is in
`BULK_UPSERT_TUPLE_LINK_TYPES`; `p2p` sets none, because the bridge writes the
`organization → object` tuples itself.
