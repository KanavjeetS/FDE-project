# Phase 3 fork spec: patch 7 (schema version) and patch 4b (deletes, re-targets)

Owner decisions D4 and D5 (`PHASE_3_PLAN.md`), tasks 3.10 and 3.11. Fork `platform/open-foundry`,
branch `ct-patches`, base `30e1e96` (`v0.4.1-ct.2`). Both patches ship in tag `v0.4.1-ct.3`; the pin
moves only after fork tests, SR5 and `make gate2` (56/56) are green, else it returns to `v0.4.1-ct.2`.
Test first: every test below is written red before the code. Paths are relative to `packages/`.

---

## Patch 7: storage schema version follows the schema (D4)

### 7.1 The defect (as found in the code)

- `api/src/schema-loader.ts` `toOntologySchema()` returns `version: 1` always.
- `server.ts:266` calls `storage.applySchema(bootCtx, spiSchema)` with it.
- Postgres `applySchema` (`storage-postgres/src/postgres-storage-provider.ts:243`) keeps a ledger
  `<dataSchema>."_schema_migrations"(version INT PK, applied_at, checksum TEXT)`. The checksum is
  `sha256(ontology DDL: audit + lineage + objectTables + linkTables + graph).slice(0,16)`. If row
  `version = 1` exists with a different checksum it throws "already applied but DDL checksum differs":
  **any pack change that alters DDL stops the server from booting.**
- The ODL `SchemaRegistry` (`schema-registry-boot.ts`, `recordSchemaVersion`) is a separate history of
  the `ParsedSchema`; it already adds a version when `canonicalKey()` changes. It is not the blocker
  and is not changed.

### 7.2 Rule

The storage version is chosen by the provider, under its migration lock, from the hash of what the
storage applies:

- **Hash = the existing ledger checksum** (DDL of the `OntologySchema` produced from the parsed
  schema by `toOntologySchema` + `generateDDL`). Reusing it is what makes existing rows compatible: a
  database whose ledger holds `(1, c)` and a pack whose DDL hashes to `c` stays on version 1 and runs
  no DDL. No new column, no backfill, no data change.
- Latest row (`max(version)`) checksum equal to the new checksum: **no new version**; behave exactly as
  today's "already applied" path (consent DDL, `reconcileColumns`).
- Different, or ledger empty, or latest checksum `NULL`: new version = `max(version) + 1` (1 when
  empty); run the DDL path as today and insert `(version, checksum)`.
- Only the latest row is compared. Going back to an older pack gives a new version (`max+1`) with a
  checksum equal to an older row; checksums are not unique. Versions only grow.
- `ParsedSchema` changes that do not change DDL (action types, enums used only by actions,
  descriptions) do not add a storage version; the ODL registry records them, as today.
- Explicit-version callers keep today's behaviour exactly (see 7.4).

### 7.3 Interface (additive)

`spi/src/storage-provider.ts`:

```ts
applySchema(ctx: RequestContext, schema: OntologySchema,
            options?: { autoVersion?: boolean }): Promise<MigrationResult>;
```

With `autoVersion: true` the provider ignores `schema.version`, picks the version by 7.2, and returns
it in `MigrationResult.toVersion`; `getSchema()` and `_currentSchemaVersion` use that version.

- **Postgres:** cheap pre-check outside the lock: `SELECT version, checksum FROM <ledger> ORDER BY
  version DESC LIMIT 1`; equal → existing no-op path (with `planColumns` / lock-on-missing-columns as
  today). Otherwise take `pg_advisory_xact_lock(0x4F46)`, **re-read the latest row under the lock**
  (another pod may have just applied the same schema: equal → recheck path, no new row), else
  `version = max+1`, `assertDistinctPhysicalNames`, reconcile, DDL, insert the ledger row, all in the
  one transaction. Two pods booting different packs serialise on the lock and each gets its own
  version; neither fails.
- **Memory:** keep `_schemaHashes: Map<number, string>`; hash = `sha256` of a stable JSON of the
  schema with `version` removed and `objectTypes`/`linkTypes` sorted by name. Same rule.
- `api/src/server.ts:266`: `const applied = await storage.applySchema(bootCtx, spiSchema, { autoVersion: true });
  spiSchema.version = applied.toVersion;` and log `Storage schema version N (new|unchanged)`.
- `toOntologySchema()` still returns `version: 1` (a placeholder, documented as such) so other callers
  and tests that build schemas do not change.

### 7.4 Must not change

- `applySchema(ctx, schema)` without options: byte-for-byte today's behaviour, including the
  checksum-drift error (existing tests and upstream callers rely on it).
- Checksum formula and the set of DDL parts in it (changing it would fail every existing ledger).
- Ledger table shape, `_ensureLedger` legacy adoption, advisory lock id, `RESET search_path`.
- `recordSchemaVersion` / ODL registry tables.

### 7.5 Unique index relaxation (needed by D6)

DDL is `CREATE ... IF NOT EXISTS` only, so dropping `@unique` from `srcRecordId` (D6) would leave
`uq_<table>_<col>` in place and D6 would have no effect. In the new-version path only (Postgres, under
the same lock and transaction): for each declared object table, drop an index named exactly
`uq_<table>_<snake(field)>` (the `generateIndex` name; use the existing `_indexesOn`-style lookup that
verifies table and column, because names over 63 bytes are cut) when that field no longer has a
unique index in the new schema. Only unique indexes of this naming pattern on declared tables are
dropped; nothing else is ever dropped (no columns, tables, link cardinality indexes, non-unique
indexes). Dropping a uniqueness constraint only relaxes it, so no data is touched. Log type and field.
Memory provider: no-op (it enforces nothing by index).

### 7.6 Tests

`storage-postgres/src/__tests__/schema-version.integration.test.ts` (`describeWithPg`, own data schema):

- V1 empty ledger, auto → version 1, one ledger row.
- V2 same schema again (new provider instance) → version 1, no new row, no DDL run (spy on query text
  or count ledger rows).
- V3 add a property → version 2, column exists, row `(2, c2)`.
- V4 drop `@unique` on a property → version 2 (or next), `uq_` index gone, `idx_` index present; data
  rows unchanged.
- V5 **compatibility:** pre-seed a ledger with `(1, checksum of schema A)` as `v0.4.1-ct.2` writes it
  (apply A without options), then boot A with auto → version 1, no new row; boot B → version 2.
- V6 revert B→A → version 3; checksum of row 3 equals row 1.
- V7 latest checksum `NULL` → new version.
- V8 two providers apply the same new schema concurrently → one new row, both return the same version.
- V9 without options, version 1 already applied with another checksum → still throws (unchanged).
- V10 `getSchema(ctx)` returns the schema under the new version.

`storage-memory/src/__tests__/memory-storage-provider.test.ts` `describe('applySchema autoVersion')`:
V1, V2, V3, V6, V9-equivalent (no options keeps `schema.version`).

`api/src/__tests__/schema-loader.test.ts` / a boot test: server boot with a changed pack against a
ledger at version 1 starts and logs version 2 (memory provider), unchanged pack logs "unchanged".

### 7.7 Files

`spi/src/storage-provider.ts`, `storage-postgres/src/postgres-storage-provider.ts`,
`storage-memory/src/memory-storage-provider.ts`, `api/src/server.ts`, `api/src/schema-loader.ts`
(doc comment only), the tests above, fork `docs/api-spec.md` (one paragraph).

### 7.8 Review points (code review, not SR5)

Lock held across the version choice; drift error preserved without options; only `uq_` indexes of
declared types dropped; no tenant data read or written.

---
## Patch 4b: `deleteObject`, `deleteLink`, `replaceExisting` on `POST /api/v1/bulk/upsert` (D5)

Base: `api/src/rest/bulk-route.ts`, `spi/src/bulk-upsert.ts`, `spi/src/ontology.ts`,
`storage-postgres/src/bulk/bulk-upsert.ts`, `storage-memory/src/memory-storage-provider.ts`
(`_doBulkUpsert`). Same route, same gate, same batch, same transaction, same audit record.

### 4b.1 Wire format (new operation kinds; existing ones unchanged)

```json
{"batchId": "b-0042", "compareProperty": "ontHash", "operations": [
  {"op": "deleteObject", "type": "Invoice", "id": "inv.bpi.7"},
  {"op": "deleteLink", "linkType": "BilledBy", "from": "inv.bpi.8", "to": "sup.bpi.9"},
  {"op": "deleteLink", "linkType": "BilledBy", "id": "lk.custom.1"},
  {"op": "upsertLink", "linkType": "BilledBy", "from": "inv.bpi.8", "to": "sup.bpi.3", "replaceExisting": true}
]}
```

- `deleteObject`: keys exactly `op`, `type`, `id` (all required). No `mode`: always soft.
- `deleteLink`: `op`, `linkType`, and either `id` or both `from` and `to` (the key is then the derived
  key, `lk:` + sha256 as in `deriveLinkKey`). Both forms, or neither, → 400 `INVALID_OPERATION`.
- `upsertLink` gains optional `replaceExisting` (boolean, only `true` is meaningful; any non-boolean
  → `INVALID_VALUE`).
- Id rules, `TENANT_IN_BODY`, `UNKNOWN_FIELD`, `TYPE_NOT_FOUND`, `TYPE_NOT_ALLOWED`
  (`BULK_UPSERT_TYPES`), 1..`maxOps` (hard cap 1000), 4 MB: all apply to the new kinds unchanged.
- `compareProperty` checks apply only to `upsertObject` operations (deletes carry no properties).

**Response 200** (additive; existing keys and meanings unchanged):

```json
{"data": {"batchId": "b-0042",
  "objects": {"created": 0, "updated": 0, "unchanged": 0, "deleted": 1},
  "links":   {"created": 1, "updated": 0, "unchanged": 0, "deleted": 1, "replaced": 1, "cascaded": 3},
  "tuples":  {"minted": 0, "failed": 0}}}
```

`deleted`, `replaced`, `cascaded` are always present (0 when none). A delete of an absent or already
deleted row counts `unchanged`. The bridge client (`dataplane/.../bridge/client.py`) reads counts by
key, so extra keys are safe; it must be extended to read the new ones.

### 4b.2 SPI (additive)

`spi/src/ontology.ts`:

```ts
| { type: 'deleteObject'; objectType: string; id: string; mode: 'soft' | 'hard' }   // existing
| { type: 'deleteLink'; linkType: string; id: string }                              // new; key resolved by the route
| { type: 'upsertLink'; ...; replaceExisting?: boolean }                            // new field
BulkUpsertCounts += { deleted?: number }            // objects and links
BulkMutationResult.upsert += { linksReplaced: number; linksCascaded: number;
                               deletedLinks: BulkCreatedLink[] }  // deleted + replaced + cascaded, operation order then key order
```

`spi/src/bulk-upsert.ts`:
- `isUpsertOperation` is unchanged; add `isAtomicOperation(op)` = upsert kinds, `deleteLink`, and
  `deleteObject` with `mode === 'soft'`. `assertUpsertBatch`: an atomic batch may hold only atomic
  operations (`deleteObject` with `mode: 'hard'` in an atomic batch → `VALIDATION_ERROR`). The
  non-atomic path is untouched: a non-atomic `deleteObject` still runs the per-operation path, and a
  non-atomic `deleteLink` → `VALIDATION_ERROR` ("requires atomic: true").
- `assertUpsertOperationShape` extended: non-empty `objectType`/`linkType`/`id` for deletes;
  `replaceExisting` boolean when present.

The route resolves a `from`/`to` `deleteLink` to its derived key before calling storage, using the
shared `deriveLinkKey` (move it from `storage-postgres` into `spi/src/bulk-upsert.ts` and export it;
memory and Postgres import it, so all three compute the same key).

### 4b.3 Semantics (both providers, identical results and codes)

**Batch keys.** One key per row per batch: `object|type|id` for upsertObject and deleteObject,
`link|linkType|key` for upsertLink and deleteLink. A repeat (e.g. upsert and delete of the same
object, or upsert and delete of the same link) → 400 `DUPLICATE_KEY` from the route, provider
`VALIDATION_ERROR` as today.

**Order inside the one transaction** (fixed, so the result does not depend on operation order):
1. object upserts (by type, rows by key; as today);
2. explicit link deletes (by link type, keys sorted);
3. object deletes (by type, ids sorted), each with its link cascade;
4. link upserts (by link type), replace step first, then endpoint check, key check, upsert (as today).

So a link upsert whose endpoint is deleted in the same batch fails `LINK_ENDPOINT_NOT_FOUND` (400)
and nothing is written. All existing time bounds (`statement_timeout 30s`, `lock_timeout 5s`,
`transaction_timeout 60s`) and `BATCH_TIMEOUT` mapping cover the new statements.

**deleteObject (soft only).**
- Live row in the tenant → `_deleted_at = now`, `_version + 1`, `_updated_at = now`, one history row
  (same as `softDeleteObject`); counted `objects.deleted`.
- Absent, or already soft-deleted, in this tenant → `unchanged`; no write, no version, no history.
  Not an error (idempotent; a replayed batch is all `unchanged`).
- Absent in this tenant but the id exists in another tenant (memory keys have no tenant) → treated
  as absent: `unchanged`, the other tenant's row untouched, no `ID_CONFLICT` (must not leak that
  the id exists elsewhere). Postgres is tenant-keyed, so this is natural there.
- Postgres: one statement per type,
  `UPDATE <table> SET ... WHERE "_tenant_id"=$1 AND "_id" = ANY($2::text[]) AND "_deleted_at" IS NULL RETURNING *`
  with ids sorted, inside a CTE that also inserts the history rows (same pattern as the upsert).
- **Cascade:** for every declared link type whose `fromType` or `toType` is this object type, live
  links of the tenant with the deleted id as that endpoint are soft-deleted (`_deleted_at`,
  `_version + 1`, `_updated_at`); counted `links.cascaded`, and listed in `deletedLinks`. Links are
  not deleted when the object was `unchanged`. Rationale: no live link may point to a deleted object
  (reads, traversals and the many-to-one partial unique indexes stay correct). Hard delete is not
  offered; link tables of undeclared (older) link types are not touched.
- Revival is unchanged: a later `upsertObject` of a soft-deleted id revives it (`updated`, version
  + 1, history row). Cascaded links are **not** revived by it; the bridge sends them again as
  `upsertLink` (revived, `updated`). Documented, tested (D-9).

**deleteLink.**
- Live link with that key in the tenant → soft delete, `_version + 1`; `links.deleted`.
- Absent or already deleted → `unchanged`. No endpoint check (endpoints may already be deleted).
- With `from`/`to`, the derived key is used; a link with the same endpoints but a caller-given `id`
  is not found by it (`unchanged`). The bridge uses derived keys only.

**replaceExisting (re-target).**
- Allowed only when the link type's cardinality is `MANY_TO_ONE`; otherwise 400 `INVALID_VALUE`,
  field `replaceExisting` (route; provider `VALIDATION_ERROR`). All P2P links but `RequisitionFor`
  (ONE_TO_ONE) and `Touches` (MANY_TO_MANY) are MANY_TO_ONE.
- Before the upserts of that link type: soft-delete every live link of that type in the tenant with
  the same `fromId` and a key different from the operation's key (`_version + 1`); counted
  `links.replaced`, listed in `deletedLinks`. Then the normal upsert runs; the partial unique index
  `uq_<table>_from (_tenant_id, _from_id) WHERE _deleted_at IS NULL` is then satisfied.
- Same transaction: if anything later fails, the replaced links are not deleted.
- If the live link already has the operation's key (same endpoints), nothing is replaced; the
  upsert is `updated`/`unchanged` as today.
- Two operations of one batch with the same link type and `fromId`, at least one with
  `replaceExisting` → 400 `DUPLICATE_KEY` field `from` (route) / `VALIDATION_ERROR` (provider).
- Without `replaceExisting` behaviour is unchanged: a second target → 409 `CARDINALITY_VIOLATION`.
- A caller key already used by other endpoints is still `LINK_KEY_CONFLICT` (409): keys never move.
- Postgres lock order: `SELECT ... FOR UPDATE` of the replaced rows (`_from_id = ANY(sorted ids)`,
  `ORDER BY "_id"`) before the endpoint `FOR SHARE` locks of step 4.

**Memory provider.** Stage everything in the existing local maps with no `await`, check, then apply,
as `_doBulkUpsert` does; the cardinality check (step 4 of today's code) runs over the final state
with replaced and cascaded links excluded. History pushed for deleted objects. Results equal
Postgres (same counts, same codes, same `deletedLinks` order).

### 4b.4 Tuples

- `tupleLinkTypes` (`BULK_UPSERT_TUPLE_LINK_TYPES`) is empty for P2P. Revocation after commit is not
  atomic with the delete, and a failed revoke would leave a grant that a replay (all `unchanged`)
  never retries. So **fail closed** in 4b: the route refuses (400 `TYPE_NOT_ALLOWED`, field
  `linkType`/`type`) a `deleteLink` or `replaceExisting` on a tuple link type, and a `deleteObject`
  of a type that is an endpoint of a tuple link type (cascade). Revocation is a later patch.
- The object -> organisation `org` tuples are owned by the bridge (`bridge/fga.py`: `converge`
  writes the missing and deletes the extra tuples, computed from what is live in `ont`). The route
  never reads or writes them. After a batch with deletes succeeds, the bridge's converge revokes the
  `org` tuple of each deleted object (bridge task, not fork). Until it runs, the tuple only grants
  access to a soft-deleted object, which reads already hide.

### 4b.5 Audit (one record per batch, as today)

`BulkAuditSummary` additive fields: `objects.deleted`, `links.deleted`, `links.replaced`,
`links.cascaded` (inside the counts objects), and `operationKinds: { upsertObject, upsertLink,
deleteObject, deleteLink, replaceExisting }` (counts). `objectTypes`/`linkTypes` (from `auditScope`)
include the types of delete operations and, for `deleteObject`, the cascaded link types that had at
least one link deleted. Still no ids, keys or values. `actionType` stays `bulk.upsert`;
`result` `success | error | denied`; error and denied records as today. `AUDIT_WRITE_FAILED` (500)
after commit stays: a retry is all `unchanged` (deletes included) and writes its own record.

### 4b.6 Errors (new or newly reachable)

| Status | Code | When |
| --- | --- | --- |
| 400 | `INVALID_OPERATION` | `deleteLink` with both or neither of `id` and `from`/`to`; unknown `op` |
| 400 | `INVALID_VALUE` (field `replaceExisting`) | not boolean, or link type not MANY_TO_ONE |
| 400 | `DUPLICATE_KEY` | same row twice (any kinds), or two re-targets of one `from` |
| 400 | `TYPE_NOT_ALLOWED` | type outside `BULK_UPSERT_TYPES`; delete/replace touching a tuple link type |
| 400 | `LINK_ENDPOINT_NOT_FOUND` | link upsert to an object deleted in the same batch |
| 400 | `VALIDATION_ERROR` | provider-level: hard delete in atomic batch, non-atomic `deleteLink` |
| 409 | `CARDINALITY_VIOLATION`, `LINK_KEY_CONFLICT` | unchanged meaning |

Deleting something absent is never an error.

### 4b.7 Must not change for existing callers

- Batches with only `upsertObject`/`upsertLink` and no `replaceExisting`: same rows, versions,
  counts (new count keys only added), codes, tuples, audit (new fields only added).
- Non-atomic `bulkMutate` (`createObject`, `updateObject`, `deleteObject` soft/hard, idempotency
  cache) and the single-object `deleteObject`/`deleteLink` APIs.
- Gate, env vars, limits, body parser order, rate limiter, error envelope, no values in logs.
- No AGE mirror writes and no per-row events for bulk deletes (as for bulk upserts); documented.

### 4b.8 Tests (red first; memory and Postgres hold the same cases)

Provider, `memory-storage-provider.test.ts` `describe('bulk delete and re-target')` and
`storage-postgres/src/__tests__/bulk-upsert.integration.test.ts` (`describeWithPg`):
- D1 delete live object → `deleted 1`, version + 1, `getObject` null, history row (PG: row count).
- D2 delete absent id and already-deleted id → `unchanged`, version not bumped, no history row.
- D3 same delete batch twice → second all `unchanged`.
- D4 cascade: object with 2 outbound and 1 inbound live link → `cascaded 3`, links soft-deleted,
  versions + 1; a link of another tenant with the same ids untouched.
- D5 deleteLink by key and by from/to → `deleted 1`; absent → `unchanged`.
- D6 upsert and delete of the same object in one batch → `VALIDATION_ERROR`, nothing written.
- D7 link upsert to an object deleted in the same batch → `LINK_ENDPOINT_NOT_FOUND`, nothing written
  (the delete is rolled back too).
- D8 a failure after deletes (e.g. bad link later) → no delete, no cascade, no replace persisted.
- D9 upsert of a soft-deleted object → revived `updated`; its cascaded links stay deleted until upserted.
- D10 tenant isolation: tenant B deletes an id that exists only in tenant A → `unchanged`, A intact,
  no `ID_CONFLICT`.
- D11 hard `deleteObject` in an atomic batch → `VALIDATION_ERROR`; non-atomic `deleteLink` →
  `VALIDATION_ERROR`; existing non-atomic delete tests still pass.
- R1 MANY_TO_ONE re-target with `replaceExisting` → `replaced 1`, `created 1`, one live link.
- R2 same without `replaceExisting` → `CARDINALITY_VIOLATION`, old link intact.
- R3 `replaceExisting` on ONE_TO_ONE / MANY_TO_MANY → `VALIDATION_ERROR`.
- R4 `replaceExisting` when the live link already has the same key → `replaced 0`, `unchanged 1`.
- R5 two re-targets of one `from` in a batch → `VALIDATION_ERROR`.
- R6 replace then a later failure → old link still live.
- R7 PG only: two concurrent batches re-targeting the same `from` → one wins, the other gets
  `CARDINALITY_VIOLATION` or succeeds after it; never two live links (check the index holds).
- R8 PG only: 1,000 deletes with cascades < 5 s.
- K1 `deriveLinkKey` from `spi` equals the previous Postgres value for a fixed vector.

API, `api/src/__tests__/bulk-route.test.ts`:
- A20 delete ops pass the gate only for allowed client, tenant and role (403 otherwise, audited).
- A21 `deleteObject`/`deleteLink` of a type outside `BULK_UPSERT_TYPES` → 400 `TYPE_NOT_ALLOWED`;
  storage not called.
- A22 `mode`, `properties` or `tenantId` on a delete → 400 (`UNKNOWN_FIELD` / `TENANT_IN_BODY`).
- A23 `deleteLink` with both/neither key forms → `INVALID_OPERATION`.
- A24 `replaceExisting: "yes"` → `INVALID_VALUE`; on a non-MANY_TO_ONE type → `INVALID_VALUE`.
- A25 with a tuple link type configured: delete/replace/endpoint delete → `TYPE_NOT_ALLOWED`.
- A26 success → one audit record with `deleted`/`replaced`/`cascaded` and `operationKinds` counts;
  serialised record and response contain no id or value (sentinel `SECRET-123` in ids).
- A27 replay of a delete batch → 200 all `unchanged`, second audit record.
- A28 response always carries the new count keys; an upsert-only batch's existing keys unchanged
  (golden body from the 4 tests already in the file).
- A29 1,001 operations including deletes → 413, storage not called.

### 4b.9 Files

`spi/src/ontology.ts`, `spi/src/bulk-upsert.ts`, `spi/src/audit.ts`, `spi/src/index.ts`;
`storage-memory/src/memory-storage-provider.ts`; `storage-postgres/src/bulk/bulk-upsert.ts`,
`storage-postgres/src/postgres-storage-provider.ts` (dispatch only); `api/src/rest/bulk-route.ts`
(validation, `auditScope`, response, header comment "it never deletes" → "soft deletes only");
the tests above; fork `docs/api-spec.md`. Project side (not fork): `docs/API.md` (remove "No delete
operation exists"), `docs/OPEN_FOUNDRY.md` (patch list, tag `v0.4.1-ct.3`), ADR-16 addendum, bridge
`client.py` count keys.

### 4b.10 SR5 security review points

1. Gate unchanged and applied before parsing: deletes need the same `azp`, tenant and role; no
   dev-mode fallback.
2. Tenant only from the token on every new statement (`"_tenant_id" = $1` in each UPDATE, the
   cascade and the replace); memory lookups compare `_tenantId`; cross-tenant id gives `unchanged`
   without revealing existence.
3. Types limited to `BULK_UPSERT_TYPES`; cascade touches only declared link types of the deleted
   object's type (a cascaded link type outside the allowlist is still cascaded: correctness over
   allowlist, recorded in audit `linkTypes`; reviewer to confirm this is acceptable).
4. Soft delete only; no hard delete path reachable from the route; history kept, versions bumped.
5. Every delete, replace and cascade is counted in the batch audit record; no ids or values in
   audit, response or logs; pg messages never logged.
6. Fail-closed on tuple link types (no stale grants); `org` tuples remain bridge-owned.
7. Limits: 1000 operations, 4 MB, timeouts; a cascade can touch many links per object: bounded by
   the 60 s transaction timeout (`BATCH_TIMEOUT`, nothing written). Reviewer to decide whether a
   cascade cap (e.g. 10,000 links per batch → 413) is needed.
8. SQL: ids only as parameters (`ANY($n::text[])`, JSON); identifiers only from the schema via
   `pgIdent`/`tableName`; lock order fixed (deadlock retry then `BATCH_TIMEOUT`).
9. Idempotency: replays are `unchanged`; no idempotency cache in the atomic path.
