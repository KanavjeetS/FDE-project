# Knowledge layer: interfaces for tasks 8.6 to 8.9

Status of the modules built under tasks 8.2 to 8.5. Everything is importable as `ct_knowledge.*`
(package at `knowledge/src/ct_knowledge`). Tests are offline: `knowledge/tests/test_kl_*.py`.

## 8.4 Auth and principals (`ct_knowledge.auth`)

- `AUDIENCE = "ct-kl"`, `ALGORITHM = "RS256"`, `JWKS_TTL_SECONDS = 600`, `UNKNOWN_KID_MIN_INTERVAL = 30`, `LEEWAY_SECONDS = 30`.
- `bearer_token(header: str | None) -> str`. Raises `AuthError` unless the header is `Bearer <token>`.
- `class JwksCache(fetch, ttl=..., clock=...)`. `key(kid)` returns the public key. It refreshes after the TTL, or once per 30 s for an unknown `kid`.
- `verify_token(token, *, issuer, jwks, leeway=30) -> Claims`. Enforces RS256 only (HS256 and `none` are refused), `kid`, `iss`, `exp`, and `aud` or `azp == "ct-kl"`. Validates `preferred_username` and reads `realm_access.roles` (ignores `offline_access` and `uma_authorization`). Raises `AuthError`.
- `class Claims(username, roles)`.
- `load_users(path=PRINCIPALS_PATH) -> dict[str, UserAccess]`. Reads `knowledge/config/principals.json` (groups and roles per Keycloak user). `UserAccess(groups, roles)`.
- `resolve_scope(claims, group_principals) -> Scope`. Maps the user's roles and groups to principal strings.
- `class Scope(username, principals)`. `principals` is a `frozenset` of `user:`, `role:`, `group:` strings. `hash()` is the sha256 of the sorted principals joined with commas. It raises `ValueError` if the list is empty.
- `principal_rows(users) -> list[tuple[str, str]]`. Rows for the `kl` principal table.
- Keycloak realm `openfoundry`. Test users are in `infra/keycloak/ct-test-users.json`.

Use: 8.7 (MCP server) calls `bearer_token`, then `verify_token`, then `resolve_scope(claims, load_users()[claims.username].groups)`. Every retrieval query filters by `Scope.principals`.

## 8.3 Parse, chunk, dedup, link, embed (`ct_knowledge.ingest`)

- `parse.parse_file(data: bytes, suffix: str, *, converter=None) -> Parsed`. Supports `.txt`, `.md`, `.eml`, `.csv`, `.xlsx`, `.pdf`, `.png`. PDF and PNG go through `converter` (a `Converter` Protocol with `to_text(data, suffix) -> str`), or lazily through Docling. Other suffixes raise `ValueError`.
- `parse.parse_change(event: Mapping) -> Parsed`. Maps a CDC change row (`op`, `lsn`, `row`, `table`) to a `Parsed`.
- `Parsed(title, doc_id, kind, status, day, keys, text, records)`. `keys` are ontology ids found in the header. `records` holds `"col: val; ..."` strings for tabular rows.
- `chunk.chunk_text(text, ...) -> list[Chunk]`, `chunk.chunk_records(records) -> list[Chunk]`. Target 400 tokens, overlap 15% (step 340). `Chunk(ord, text, numbers_sig)`. `numbers_sig(text)` is a canonical signature of the numbers, used by the near-duplicate guard.
- `dedup.exact_hash(data: bytes) -> str` (sha256). `dedup.near_groups(texts: Mapping[str, str], *, threshold=0.85) -> dict[str, str]`. LSH banding (32 bands x 4 rows), union-find, numbers guard. Returns key to group id (smallest key in the group). `dedup.canonical_key(members) -> str` picks signed or approved first, then earliest day, then key. `Member(key, status, day)`.
- `link.KeyIndex(keys)`, `link.load_index(conn) -> KeyIndex` (reads only `id` from `ont.supplier`, `ont.purchase_order`, `ont.invoice`). `link.link(text, index) -> list[Link]`, `links_for(texts, index)`. `Link(object_type, object_key, validated)`. Only keys that exist in `ont` validate. The ingest role cannot read vendor codes or PO numbers, so those are resolved at query time by the router.
- `embed.Embedder` Protocol: `dim`, `model_id`, `embed(texts) -> list[list[float]]`. `embed.FastEmbedder(model_dir, *, threads=4)` wraps fastembed `BAAI/bge-small-en-v1.5` at the pinned revision (`PINNED_REVISION = aa8f8b060edb00e03bfdd08813a2949946c8ba55`, HF repo `Qdrant/bge-small-en-v1.5-onnx-Q`). `DIM = 384`.
- `embed.HashEmbedder` is a deterministic fake (`model_id = "hash-fake-384"`). Tests and dry runs only.
- `embed.EmbeddingCache` Protocol: `get_many(hashes, model_id) -> dict[hash, vector]` and `put_many(items, model_id)`. `embed.MemoryCache` (tests) and `embed.PgEmbeddingCache(conn)` (table `kl.embedding_cache`, `ON CONFLICT DO NOTHING`, `::vector`).
- `embed.embed_texts(texts, embedder, cache) -> EmbedResult(vectors, embed_calls, cache_hits)`. The cache key is `text_hash(text)` (sha256 of the chunk text).
- `embed.download(model_dir) -> Path` and `embed.snapshot_dir(model_dir)`. Model files live under `KL_MODEL_DIR` (default `data/work/models/hf`, about 65 MB).
- CLI: `python -m ct_knowledge.ingest.embed --download` and `--smoke N`.

## 8.5 Router and metrics (`ct_knowledge.router`, `ct_knowledge.metrics`)

- `router.route(question: str) -> Route`. Raises `ValueError` on an empty question.
- `Route(kind, params, parts)`. `kind` is one of `lookup`, `sql`, `graph`, `hybrid`, `composite`. `parts` holds the sub-routes of a composite.
- Rules, in order: composite (only when the question has one ` and ` and both halves are sql, graph, or lookup); metric match gives `sql` (aggregate words plus an id still go to sql); relation words (`linked to`, `related`, `mention`, `path from`, `connected to`, `references`) give `graph`; any id gives `lookup`; else `hybrid`. Deviation from D8 is recorded as ADR-23.
- `router.entities(text) -> dict[str, list[str]]` with keys `supplier`, `purchase_order`, `invoice`, `document`. Vendor codes are normalised to `vendorID_NNNN`. PO numbers (10 digits) are recognised.
- `sql` params: `{"metric": name, "params": {...}}`.
- `metrics.load_catalog(path=CATALOG_PATH) -> dict[str, Metric]`. `CATALOG_PATH = knowledge/config/metrics.yaml`. Validates each SQL: one SELECT, no separators or comments, placeholders match the declared parameters, only `kl.v_*` views. Raises `MetricError`.
- `metrics.build(name, params, catalog=None) -> tuple[str, dict[str, Any]]`. Returns the fixed SQL text and the bound values. The supplier code type is `^(vendorID_\d{1,9}|sup\.[a-z0-9]{1,40}\.[A-Za-z0-9._@-]{1,160})$`. The server never builds SQL from user text.
- Catalog metrics: `invoices_on_hold`, `open_po_value`, `invoices_by_status`, `documents_by_source`. Each reads a `kl.v_metric_*` view through `kl.v_supplier`, so the role predicates apply.

## 8.2 Corpus (`ct_knowledge.corpus`)

- Entry: `python -m ct_knowledge.corpus [--out DIR] [--docs N] [--seed S]`. Defaults: `data/raw/enterprise`, 4000 docs, seed 7. Reads `ont` read-only through `ct_dataplane.db.settings()`.
- `generate.build_corpus(out, snapshot, *, n_docs, seed, users) -> dict` (summary). `read_snapshot(conn, ...) -> Snapshot`.
- Layout under `data/raw/enterprise/`:
  - `sharepoint/tree/<dept>/<loc>.md` and `sharepoint/delta/page-NNNN.json` (Graph-style delta pages; the last page carries `@odata.deltaLink`; each item has `permissions[].principal`).
  - `s3/<dept>/<loc>.md` (S3 keys; `source_uri` `enterprise/s3/...`).
  - `files/txt/...` and `files/eml/...` (local_files, relative paths under `data/raw/enterprise`).
  - `docs/DOC-NNNNNN.{pdf,png}` (documents connector).
  - `tables/supplier_scorecard.csv`, `tables/invoice_holds.csv`, `tables/po_summary.xlsx` (tabular connector).
  - `db/changes.jsonl`: CDC events `{"lsn": "0/%08X", "op", "row": {...}}`. 300 rows.
  - `acl.jsonl`: one row per location, `{"principals": [...], "source_system": "...", "source_uri": "..."}`. Principals are `group:<name>`, `role:<name>`, or `user:<name>`. Exact copies gain `group:exec`.
  - `questions.jsonl`: 50 rows (below).
- Corpus counts (real run, seed 7): 4000 documents, 6003 locations, 1200 exact copies (30% of non-legal text docs), 600 near copies (15%), 200 hard negatives (`DOC-HN-NNNNNN`), 300 CDC changes, 50 questions.
- Question row: `{"id": "Q01".."Q50", "question", "kind": unstructured|lookup|structured|graph|permission, "expected_doc_ids": [...], "expected_value": str|null, "expected_fact": str, "users": {"allowed": [...], "denied": [...]}}`. Counts: 20/10/10/5/5.
- Structured questions: `expected_value` is a two-decimal EUR amount, `expected_fact` is `count=N` or `open_pos=N`. The on-hold questions have exact answers of 0 (see deviations).

## Deviations and notes for the coordinator

1. Dev ontology has zero on-hold invoices (`ont.invoice.on_hold` is false for all 229,667 rows and `hold_comment` is empty). The five on-hold questions therefore have exact answers of 0 and the on-hold metric returns no rows. I did not change the migration or the view. Seeding holds is a data decision for the owner.
2. Corpus is 4000 short docs, so the chunk count is far below the plan's 25 to 40k estimate. Measure it with the real ingest run.
3. Router order differs from D8 (ADR-23): a metric match comes before the id rule.
4. `Scope` and `Route` live in `auth.py` and `router.py`. No `contracts.py` exists yet. Reconcile if 8.0 adds one.
5. The model pin lives in `embed.py` (`PINNED_REVISION`). `models.json` (task 8.10) is not written by me.
6. XLSX bytes vary between builds (zip timestamps). Text content is deterministic for a seed.
7. Ingest reads only `id` from `ont`, so vendor codes and PO numbers in text are not linked at ingest. The router resolves them.

## 8.6 Connector driver and incremental pipeline (`ct_knowledge.ingest`)

- `connectors_run.load_location_acl(path=ACL_PATH) -> dict[tuple[str, str], tuple[str, ...]]`. Keys are `(source_system, source_uri)` from `data/raw/enterprise/acl.jsonl`.
- `connectors_run.build_connectors(root, *, load_id, ingested_at, store, converter, acl) -> list[Connector]`. One Phase 1 connector per source type (documents, local_files, tabular, postgres_cdc, sharepoint, s3), wrapped so each envelope takes its ACL and URI prefix from the sidecar.
- `connectors_run.run_pass(connectors, *, load_id, sink, dead_letters) -> PassResult`. Full re-read (no saved cursor, so a changed ACL reaches `raw.location_acl`). `PassResult(envelopes: tuple[Envelope, ...], summaries: dict[str, RunSummary], failed_systems: frozenset[str], dead_keys: frozenset[tuple[str, str]])`. `dead_keys` are the (system, uri) locations dead-lettered in this pass; they are never purged.
- `pipeline.main(argv=None) -> int` (`python -m ct_knowledge.ingest.pipeline`). Writes the raw layer as `ct_ingest`, then writes `kl.*` as `ct_kl_ingest` in one transaction, bumps `kl.data_version` once when anything changed, prints a JSON report.
- `pipeline.IngestReport(documents, locations, chunks_new, embed_calls, cache_hits, purged_locations, purged_documents, data_version_before, data_version_after, raw_new, raw_duplicate, dead_lettered, seconds)`.
- `ingest.convert.CachingConverter(inner, cache_dir)`. Caches Docling output by SHA-256 of the bytes, so a rerun converts nothing.

## 8.7 Retrieval, session, cache (`ct_knowledge.db`, `retrieve`, `graph`, `cache`)

All retrieval runs inside `db.scoped`. Nothing here takes a user, principal or role argument: the principals come from `Scope` (auth.py), so the database filters rows by RLS.

- `db.scoped(conn, scope: Scope, *, ef_search: int = 40, max_scan_tuples: int = 20000) -> Iterator[psycopg.Cursor]`. A context manager. Opens a transaction, runs `SET LOCAL ROLE ct_kl_reader`, `set_config('ct.principals', ','.join(sorted(scope.principals)), true)`, `hnsw.ef_search`, `hnsw.iterative_scan = relaxed_order`, `hnsw.max_scan_tuples`. `scope.hash()` equals `kl.current_scope_hash()` (test-enforced).
- `retrieve.hits.Hit(chunk_id: int, content_hash: str, near_group_id: str | None, source_uri: str, text: str, score: float, stage_scores: dict[str, float])`. Frozen.
- `retrieve.bm25.search(cur, query: str, *, limit: int = 50) -> list[Hit]`. Postgres full-text `ts_rank_cd` over `kl.chunk.tsv` (`websearch_to_tsquery`, English). `stage_scores={"bm25": score}`.
- `retrieve.vector.search(cur, vector: Sequence[float], *, limit: int = 50, mode: Literal["exact", "hnsw", "halfvec"] = "hnsw") -> list[Hit]`. Cosine distance on `kl.chunk.embedding`. `exact` disables index scans for the statement; `halfvec` uses `embedding::halfvec(384)`. `stage_scores={"vector": 1 - distance}`.
- `retrieve.fuse.rrf(rankings: Sequence[Sequence[Hit]], *, k: int = 60, limit: int = 50) -> list[Hit]`. Reciprocal rank fusion. `stage_scores` gains `"rrf"`.
- `retrieve.fuse.collapse(hits: Sequence[Hit]) -> list[Hit]`. Keeps the best hit per `near_group_id` (or per `content_hash` when there is no group). Order preserved.
- `retrieve.rerank.Reranker` (Protocol): `score(query: str, passages: Sequence[str]) -> list[float]`. `retrieve.rerank.FastReranker(model_dir, *, threads=4)` (fastembed TextCrossEncoder, optional, `KL_RERANK=1`). `retrieve.rerank.rerank(query: str, hits: Sequence[Hit], reranker: Reranker, *, top: int = 50) -> list[Hit]`. `stage_scores` gains `"rerank"`.
- `retrieve.hybrid.search(cur, question: str, vector: Sequence[float], *, k: int = 10, reranker: Reranker | None = None, vector_mode: str = "hnsw", pool: int = 50) -> list[Hit]`. BM25 and vector, each `pool` deep, RRF, collapse, optional rerank of the top 50, then `k`.
- `graph.traverse(cur, object_type: str, object_key: str, *, depth: int = 1) -> Graph`. `object_type` is `supplier`, `purchase_order` or `invoice`. `depth` 1 or 2, else `ValueError`. `Graph(nodes: tuple[tuple[str, str], ...], edges: tuple[tuple[str, str, str, str], ...], documents: tuple[str, ...])`. Walks `kl.v_ont_edge` in both directions, and returns the `content_hash` values of documents linked from `kl.v_doc_link` to any visited node.
- `cache.normalise(question: str) -> str`. Legacy lowercase form (not used to match current exact-cache keys).
- `cache.has_entity(question: str) -> bool`. True when the question names an id or contains a number.
- `cache.data_version(cur) -> int`. Reads `kl.data_version`.
- `cache.get_exact(cur, scope: Scope, question: str, version: int) -> dict | None`. Key: `(scope.hash(), version, "KL2:" + whitespace_collapsed_question)`. Case and punctuation are preserved so distinct IDs never alias. The uppercase epoch marker cannot occur in legacy lowercase keys.
- `cache.get_semantic(cur, scope: Scope, vector: Sequence[float], version: int, *, threshold: float = 0.95) -> dict | None`. Only rows from the current key epoch with `has_entity = false`. Cosine at least `threshold`.
- `cache.get_current(cur, scope, question) -> (version, answer_or_none)`. Reads both fields at one PostgreSQL statement snapshot; absent version metadata is an error.
- `cache.put(cur, scope: Scope, question: str, version: int, answer: Mapping[str, object], *, vector: Sequence[float] | None = None) -> None`. The caller passes the generation observed before retrieval, not a fresh version. Inserts once via the unique key; a duplicate is benign, an observed concurrent generation change raises a retryable request error instead of returning or storing the old answer. The RLS insert policy checks `scope_hash = kl.current_scope_hash()`.
- Cache rows for an old `data_version` are deleted by the pipeline in the same transaction that bumps the version (D9 purge).


### Cache rollout and evidence boundary

The original unprefixed exact and semantic entries are deliberately cold after this release.
No schema migration, table purge or permission change is required. Drain old readers before a
rollback: legacy code did not enforce an epoch on semantic reads. The pipeline cleans up old
generations on its next ingest. A writer racing the purge can leave an old-generation row; current
reads cannot see it. All data/ACL mutations must publish a generation change atomically, as the
ingest pipeline does. These checks cannot notice upstream changes that bypass that contract;
they do not promise retroactive revocation after the final statement snapshot.

A normal exact-hit transaction now issues **3 application statements instead of 7** (restricted
role, transaction-local settings, scoped generation+answer); this excludes transaction control,
connection setup, HTTP, authorization and audit. Ordinary metric/lookup setup now needs two
statements instead of five. These are statement counts, **not** elapsed-time or Gate 8 passes.


To verify concurrent inserts and invalidation natively, run
`CT_KL_CACHE_NATIVE=1 uv run pytest knowledge/tests/test_kl_cache_postgres.py` with non-root
PostgreSQL `initdb`/`pg_ctl` on PATH and pgvector available. The test starts its own private
Unix-socket cluster (no TCP listener, no supplied DSN), installs the cache schema and RLS from
migration 0016, and asserts a real blocking conflict, cross-scope isolation, legacy-epoch miss,
and discarded pre-invalidation results. This narrow fixture is not a replay of the full service.

For comparable before/after **local exact-cache** timings, copy that test file unchanged into a
separate clean worktree at baseline `a56110c77807caffacc600a1a2f30357447621af`. Run on each
worktree with its own source tree first in `PYTHONPATH`:
`CT_KL_CACHE_NATIVE=1 CT_KL_CACHE_BENCH=1 uv run pytest -qs knowledge/tests/test_kl_cache_postgres.py -k mixed_scope_exact_lookup_latency`.
Each run seeds 256 distinct answers across eight principal sets sharing one group, then reports
three deterministic shuffled rounds of 256 hits / 64 misses with raw nanosecond timings. Each
observation includes opening a new local connection plus scoped transaction and read; no simulated
latency, full HTTP, cross-network traffic or production data. Compare per-arm p50/p95 on matched
hardware and alternate baseline/candidate run order. Report wall time only after running it.

In kernels that do not implement AF_UNIX sockets, explicitly set `CT_KL_CACHE_LOOPBACK=1`.
This creates a new cluster bound **only** to ephemeral IPv4 loopback, with a random per-cluster
SCRAM credential and no Unix listeners. The fixture verifies its listener and HBA rules, refuses
an existing DSN, and stops its own postmaster before cleaning up. Never compare a TCP/SCRAM
result with a Unix-socket result as though they were identical transports.

### Opt-in bounded reader pooling

`KL_READER_POOL_SIZE=0` (default) keeps existing per-operation connections. A value of 1–16
lets the knowledge MCP backend and exact-cache share a finite pool; the audit writer never borrows
from it. Configure only the application DB login (never the owner); privileged logins fail the
connection check. The pool starts empty, gives up after one second in its allocation queue, and admits at most
twice its capacity as waiters. It times out SQL and idle transactions at five seconds. Capacity is
**per process**, not a global limit. Choose a size within your process-count × DB connection budget.
No settings are enabled or deployed by this change.

Each checkout verifies the restricted role and absence of inherited principals. Each operation
still sets role and caller principals **inside its own transaction**. On check-in, unfinished work
is rolled back, `DISCARD ALL` clears session state, and the restricted role is restored before
another caller can borrow; a failed reset destroys the connection. The pool closes on normal or
exceptional server shutdown. Cold database calls that hit a concurrency or statement limit return
errors rather than silently using unbounded fresh connections.

Separate from the original exact-cache experiment, use `CT_KL_CACHE_TRANSPORT_ARM=direct` or
`pooled` with the native benchmark to compare the same candidate SHA and unprivileged login, with
only the actual connection strategy changed. Both arms run the same seeded 8-principal schedule;
the pooled case uses one physical connection. This deliberately isolates connection reuse and
does not cover a remote full-service SLO, real identity provider, queue throughput, corpus, or
vector search.


The pooling-native gate also sends three real, locally signed MCP HTTP requests against the
fixture supplier view (one fictional row), answer cache and PostgreSQL audit sink. It verifies a
buyer's cold answer, a different user's "not found" response and the buyer's exact cache hit, plus
all three database audit records. Local test keys replace the identity provider. This is an
integration proof, not a production deployment, live SSO test or full-corpus p95.
