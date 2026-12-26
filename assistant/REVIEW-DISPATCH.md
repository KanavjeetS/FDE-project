# Human review dispatch: reservation and reconciliation

The review CLI no longer submits a state-changing action before obtaining its durable
decision reservation. There are still no automatic actions: a named operator supplies
a human approve/edit decision explicitly, and the actual actions service separately
enforces its configured authority and confirmation checks. The CLI's person is an
operator-supplied identity label, **not an SSO assertion**.

1. `PROPOSED`: validate the human's edits/target, perform a read-only precheck where
   applicable. Concurrent rejection can still win now, with zero external submission.
2. `DISPATCH_PENDING`: in one PostgreSQL transaction, compare-and-set the run
   status and insert immutable `ops.assistant_dispatch` intent: actor, verdict,
   edit diff, SHA256 of exact human decision (actor label, verdict, edits, send,
   note and run), original action request body, deterministic `ai-<run_id>` ID,
   attempt number and 30s claim lease. Commit **before** POST. Reject or distinct
   approval/edit cannot win while reserved. No database transaction is held over
   the network.
3. The actions API accepts a new request at HTTP202 and a same-body accepted
   replay at HTTP200 with `duplicate:true`. Only matching action ID and accepted
   receipt permit atomic status + feedback + reservation settlement. `APPROVED`
   and `EDITED` mean **accepted for service processing**, not that ERP execution,
   email delivery or payment happened.
4. A definitive business refusal (first attempt, no later attempt) enters
   `DISPATCH_REFUSED` with reason. This is distinct from a human
   rejection. Precheck refusal before reservation stays `PROPOSED`. A refused
   dispatch never becomes a rejected ledger or permits a changed payload retry;
   request a new run for a new human decision.
5. On timeout, 5xx, HTTP503/429, malformed or mismatched receipt, reused ID, or
   any refusal after an uncertain earlier attempt: retain reservation as uncertain.
   Rejection/cancellation is not evidence that a remote submission was undone.
   Do not clear the reservation. There is no separate trusted remote status
   endpoint in the shipped action API; a human may retry the exact previous CLI
   decision, same actor label, edits/send flags, and original serialized action
   ID/body. An active claim prevents other attempts until it expires. After loss
   or expiry, an identical replay uses the service's transactionally locked
   idempotency ledger. A retry does not rerun mutable prechecks/rebuild data;
   the action service remains responsible for actual authority on first submission.
   After an uncertain dispatch, a different human request is refused; if the
   same-body replay cannot obtain a matching success receipt, a human must check
   the service/action ledger through their authorized operations process. No
   auto retries, deletion, rollback or new action IDs occur.

`review show RUN_ID` displays current run and dispatch state, attempt and reason,
without the request body. Pending and dispatch refusal have nonzero CLI exits; normal
approved/edited/rejected status remains unchanged. Pending dispatch is neither
approval nor rejection. The original human intent remains immutable under SQL
triggers even for the DB owner. No raw API token/credential is in the reservation.

## Migration and rollback

Quiesce old review workers **before** applying 0018. Deploy the new reader/writer
after schema-first migration; do not allow old review binaries to submit actions
alongside the reservation protocol. Migration extends the run status constraint,
replaces the guard function, and adds its own append-only intent table/grants.
Existing finalized historical runs and feedback remain intact (tested against
a populated pre-0018 schema; migration can be reapplied). A stateful approval
cannot jump directly from PROPOSED to APPROVED/EDITED under the new guard.

Do not downgrade while any dispatch is pending or uncertain. Retain 0018 data
and reconcile through the matching intent/idempotency ledger first; reverting
only the CLI cannot adjudicate uncertain actions and dropping intent records
can cause duplicates. If service/transport is unavailable, preserve state and
escalate to the authorized human/operator. The review protocol does not claim
SSO or full production failover.

## Verification

Offline suite exercises barriers for rejection-first and approval-first,
matching actor label/decision and no duplicate submission while leased,
lost accepted receipt, expired-lease recovery, duplicate-accepted 200, mismatched
receipt, terminal refusal, uncertain retries. Native independent PostgreSQL
test uses actual PgRunStore and SQL migration on fresh synthetic disposable
PG16.2 and an in-process action adapter, not actual ERP/customer/provider action.
The first startup fixture used SQL_ASCII; it stopped before DB mutation due a
bytes/text identity mismatch. UTF-8 fixture succeeded.

Opt-in integration test: create a dedicated fresh loopback-only PostgreSQL cluster
with UTF8, empty database `fde_assistant_dispatch_test`, local nonce marker file
`fde_dispatch_fixture_nonce` in the newly initialized PGDATA (random >=32 characters),
and set `FDE_ASSISTANT_DISPATCH_TEST_PGDATA`, `FDE_ASSISTANT_DISPATCH_TEST_NONCE`,
and `FDE_ASSISTANT_DISPATCH_TEST_DSN` (explicit host 127.0.0.1 and port, no routing
service). Run `pytest assistant/tests/test_assistant_dispatch_pg.py -q`.
The fixture validates the server address, data directory/nonce, database name and
empty schema before modifying cluster roles or schema. Never use production or
a shared cluster. The test applies 0015 with minimal synthetic dependencies,
populates a historical decision, reapplies actual 0018 twice, and validates
separate-connection races and ledger/intent invariants. Test adapter's accepted
side effect is only an in-memory dict keyed by stable ID; no live action network.

Final native receipt (isolated PostgreSQL 16.2 UTF-8, six tests, all passed in
0.66s; cluster stopped/deleted):
- Rejection before reservation wins; zero fake submissions.
- Approval reservation wins; competing rejection and live same-decision retry cannot submit.
- Lost accepted reply; two identical receipt requests, one fake accepted ID, one approval feedback.
- SQL intent mutation and direct pending-to-rejected transition refused.
- Real PostgreSQL trigger fault on feedback insert rolls back settlement, retains reservation;
  after simulated lease expiry, explicit same-intent retry settles with one accepted ID.
- First authoritative refusal is DISPATCH_REFUSED, not REJECTED and not an approval.

## Exact HTTP wire identity (0019)

The action ingress hashes the **raw HTTP request bytes**, not a parsed JSON object.
PostgreSQL JSONB reorders object keys, so an apparently identical Python dict can
generate a different on-wire digest. Migration 0019 adds a nullable immutable
`wire_sha256` column; it **never guesses/backfills** the wire identity of older
pending 0018 rows. Such records stay pending with `DISPATCH_WIRE_UNVERIFIED`:
no network retry, cancellation, new ID, or state change. Reconcile them manually
through the authorized service ledger. Historical final runs remain unchanged.
Quiesce old review workers, apply both migrations in order before serving new
review code. Retain migration 0019 and 0018 records on rollback; do not run old
review clients alongside the new protocol.

New reservations hash the exact canonical sorted-key compact UTF-8 JSON bytes
(with non-ASCII characters preserved, NaN forbidden) before reserving. Both
initial POST and retries serialize via the same encoder and explicitly set the
JSON content type. Every send checks the immutable reserved hash; a mismatch
remains pending with `DISPATCH_WIRE_MISMATCH`, with no submission. Same logical
JSON is not enough unless it yields the exact previously reserved bytes.

Verified on the native PostgreSQL fixture plus a **real action ASGI API** bound
to 127.0.0.1 with actual raw-body hashing, advisory transaction lock and
`ops.webhook_request` PostgreSQL ledger. The action-service execution function
was replaced with a synthetic recorder writing only a fixture action row.
No genuine ERP/customer action or provider was contacted. A deliberately
historical unsorted JSON body (including nested keys and a non-ASCII value) got
202 accepted then 409 ID_REUSED after a JSONB read/re-serialize. The legacy
pending reservation itself could not be sent by the new CLI. A new canonical
reservation got 202 accepted, its reply was deliberately lost, then the same
human decision got HTTP200 duplicate through the actual API, exact identical
request bytes and same ledger SHA. One synthetic accepted action row and one
approval-feedback row for this ID; no competing effect or automatic replay.
Seven native tests passed in 1.47s, including all original race/fault/recovery
controls. PG fixture applies 0019 twice and retains the pre-0019 pending record
without inventing a wire hash. All clusters and the localhost ASGI test server
were stopped after verification.
