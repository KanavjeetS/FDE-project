# Phase 8 — Knowledge layer, MCP server and benchmark: plan and build spec

Status: DRAFT, 19 Dec 2026, for owner approval. Source of truth: kit `docs/DESIGN.md` §11,
`docs/BUILD_PLAN.md` Phase 8, `docs/EXECUTION_PLAN.md` (Phase 8, gap G10), ADR-11, ADR-12,
ADR-13 item 8 (embedding model approved). Deviations go in ADR-23. Time box: about 8 hours of
parallel Haiku work plus Opus review. No code, data or ERPNext write is made by this plan.

## 1. Scope and Gate 8

Build `knowledge/` (package `ct_knowledge`), starting from `spike/kl_bench`:

1. Ingest an enterprise corpus of every source type **through the Phase 1 connectors**
   (local files, SharePoint mock delta, S3 on SeaweedFS, tabular CSV/Excel, documents via
   Docling, database via `postgres_cdc`/`mysql_mariadb`), so permissions arrive in
   `raw.location_acl` exactly as in Phase 1.
2. Build `kl.*` from `raw.manifest`: parse, chunk, de-duplicate (exact, near, linked never
   deleted), embed (hash-aware, only new content), link to ontology keys.
3. Query layer: router (lookup / SQL metric / graph / hybrid / composite), hybrid retrieval
   (BM25 + pgvector HNSW, permission pre-filter on a principal array with GIN and iterative
   scans, RRF, optional rerank, collapse by canonical document), caches keyed by permission
   scope and data version.
4. One MCP server: identity from the authenticated session (Keycloak OIDC bearer token),
   Postgres RLS with `SET LOCAL` principals, every view `security_invoker = true`.
5. Benchmark on pgvector: the naive pipeline first, then one optimisation at a time, plus an
   end-to-end latency budget.

**Gate 8** (kit: "`make bench` produces the before/after report on the user's data; cross-user
read attempts fail; end-to-end latency budget measured"):

| ID | Check | Command |
| --- | --- | --- |
| G8.1 | Every source type lands through its Phase 1 connector; a rerun embeds 0 chunks; changing one document re-embeds only its chunks; `kl.data_version` bumps once per load | `make kl-corpus && make kl-ingest && make kl-ingest` then `pytest tests/gate8/test_ingest.py` |
| G8.2 | `make bench` writes `build/kl-bench/report.md` and `results.json` with rows B0 to B8 (section 4), each with p50, p95, distinct docs in top 10, hit@10 against the question set, short-result count, index size, embed calls and LLM tokens | `make bench` |
| G8.3 | Cross-user reads fail (8 attempts, section 2 D7) | `pytest tests/gate8/test_cross_user.py` |
| G8.4 | End-to-end latency budget measured through the MCP HTTP endpoint: per-stage p50/p95 for 200 questions (token check, route, query embed, retrieve, rerank, SQL, answer, serialise); pass/fail against the budget in D10; LLM stage measured only when enabled | part of `make bench` (`report.md` section "Latency budget") |
| G8.5 | Structured question ("total value of invoices on hold for supplier X") routed to SQL equals a direct SQL total; the B0 retrieval answer is shown wrong | `pytest tests/gate8/test_router_sql.py` |
| G8.6 | Every MCP call has a `kl.query_log` row; no token, password or key in logs, rows or report | `pytest tests/gate8/test_audit.py` |
| G8.7 | `ct_knowledge` coverage at least 85 percent; `make lint` clean | `make test-py && make lint` |
| G8.8 | All Gate 8 tests together | `make gate8` |

Gate 8 is signed off on the owner's data when it exists (G10). Until then it runs on the seeded
generated corpus (section 2 D1) and ADR-23 records that.

## 2. Decisions (recorded in ADR-23)

- **D1 Data.** `data/raw/enterprise/` does not exist and the owner's 20–50 questions do not
  exist (gap G10). The plan follows the EXECUTION_PLAN fallback: `python -m
  ct_knowledge.corpus` writes a seeded (seed 7) corpus tagged `synthetic` into
  `data/raw/enterprise/` with this tree: `sharepoint/` (folder tree plus mock delta pages, as
  the Phase 1 fixture), `s3/` (uploaded to bucket `ct-raw` under `enterprise/`), `files/`
  (txt, md, eml threads), `docs/` (about 60 PDF and 20 PNG scans for Docling; keep small,
  Docling is the slow step), `tables/` (CSV and one XLSX), `db/` (one changes JSONL for
  `postgres_cdc`). About 4,000 unique documents, 30 percent exact copies at other locations,
  15 percent near copies, 200 hard negatives (one number or date changed), about 25–40k
  chunks. Documents cite real ontology keys sampled read-only from `ont.supplier`,
  `ont.purchase_order` and `ont.invoice` so links and graph hops work. Each location gets
  principals from section D6. The generator also writes `questions.jsonl`: 50 questions with
  expected answers and expected document ids (20 unstructured, 10 lookup, 10 structured, 5
  graph, 5 permission-sensitive). When the owner's dataset arrives, it replaces the corpus and
  questions with no code change (same paths and same JSONL schema).
- **D2 Embeddings, free and local.** `fastembed` (ONNX Runtime, CPU, no torch at query time)
  with `BAAI/bge-small-en-v1.5` (ADR-13 item 8, 384 dimensions, about 67 MB quantised ONNX),
  revision pinned in `knowledge/config/models.json`, weights cached under
  `data/work/models/hf/` after the owner approves the download. Batch 64, threads = 4 (leaves
  cores for Postgres). Embeddings cached by chunk content hash (`kl.embedding_cache`), so a
  rerun embeds nothing. Tests use a deterministic fake embedder (hash to vector), never the
  model. RAM: model about 300 MB resident; total ingest under 1.5 GB.
- **D3 Rerank (optional step).** fastembed `TextCrossEncoder` `Xenova/ms-marco-MiniLM-L-6-v2`
  on the top 50; on by flag `KL_RERANK=1`. If its download is refused or p95 breaks the budget,
  the bench row records it and the service default is off.
- **D4 Store.** All in the core Postgres (pgvector 0.8.7 image), schema `kl`, new migration
  `0016_kl.sql` (0014 and 0015 are reserved for Phases 6 and 7; rename to the next free number
  at merge if that changes, nothing else references the number). Tables:
  `kl.document` (content_hash PK, canonical flag, status, title, mime, source_system,
  near_group_id), `kl.doc_location` (source_system, source_uri, content_hash, principals
  text[]), `kl.chunk` (chunk_id, content_hash, ord, text, tsv tsvector generated `english`,
  embedding vector(384), numbers_sig text, principals text[] = union over the document's
  locations, near_group_id), `kl.doc_link` (content_hash, object_type, object_key, validated),
  `kl.dataset` / `kl.dataset_column` (tables as datasets with column profiles),
  `kl.embedding_cache`, `kl.data_version` (single row, bigint), `kl.answer_cache`
  (scope_hash, data_version, question_norm, question_vec vector(384), answer jsonb, has_entity),
  `kl.user_principal` (username, principal), `kl.query_log` (append-only), `kl.bench_run`.
  Indexes: HNSW `vector_cosine_ops` (m 16, ef_construction 64) on `kl.chunk.embedding`;
  expression HNSW on `embedding::halfvec(384)` (bench step B8); GIN on `principals`; GIN on
  `tsv`. BM25 is Postgres full-text `ts_rank_cd` (no `pg_search` extension: not in the image).
- **D5 Roles and RLS.** Migration adds `ct_kl_ingest` and `ct_kl_reader` (NOLOGIN, granted to
  `ct_app`, used with `SET LOCAL ROLE`, as ADR-11). RLS enabled on `kl.chunk`,
  `kl.document`, `kl.doc_location`, `kl.doc_link`, `kl.dataset*`, `kl.answer_cache`:
  reader policy `principals && kl.current_principals()` where `kl.current_principals()`
  returns `string_to_array(current_setting('ct.principals', true), ',')` and NULL when unset
  (no setting means no rows, as ADR-11). The reader has no grant on `raw`, `ops`, `ont` base
  tables or `kl.user_principal`. Structured and graph reads go through views `kl.v_*` created
  `WITH (security_invoker = true)` and owned by the migration account; the ontology views
  carry a role predicate (`kl.current_principals() && ARRAY['role:analyst','role:ap_clerk',
  'role:ap_manager','role:buyer','role:approver','role:admin']`), because `ont.*` has no RLS
  and enabling it would change Phases 2 to 7 (ADR-23 records this; RLS on `ont` is a
  follow-up). For the views to work under security_invoker, `ct_kl_reader` gets column-level
  SELECT on the ontology columns the views use; the server never sends free SQL, so there is
  no path for a model to query those tables directly (D8).
- **D6 Identity and principals.** The MCP server is a streamable-HTTP server (`mcp` Python
  SDK, FastMCP) on `127.0.0.1:${KL_MCP_PORT:-8765}`. Every request needs `Authorization:
  Bearer <access token>` from Keycloak realm `openfoundry` (foundry profile, test users in
  `infra/keycloak/ct-test-users.json`). The server verifies RS256 against the realm JWKS
  (cached 10 min), `iss`, `exp`, and audience/azp `ct-kl` (new public client added by the
  wiring task to the realm import script). Identity = `preferred_username`; principals =
  `user:<name>`, `role:<realm role>` from the token, plus `group:*` rows from
  `kl.user_principal` (seeded from `knowledge/config/principals.json`: finance, procurement,
  legal, exec, it). Corpus ACLs use the same names; `ct-nobody` gets no group and no role.
  No tool takes a user, principal or role argument; tool input schemas set
  `additionalProperties: false`. The on-behalf-of token exchange is a cut (ADR-23): the token
  already names the person. Unit tests use a local RSA key pair and a fake JWKS; the gate uses
  real Keycloak tokens (password grant for test users, passwords from env `CT_PW_*`, never
  printed).
- **D7 Cross-user attempts (G8.3).** (a) a `group:legal`-only document never appears in
  `search_documents` for `ct-buyer`, and `get_object` on its id returns not found (same reply
  as a missing id); (b) `SET LOCAL ROLE ct_kl_reader` with buyer principals selects 0 rows of
  it from `kl.chunk`, and with no principals 0 rows of anything; (c) calling a tool with an
  extra `user`/`principals` field is rejected by schema; (d) no token, a bad signature, an
  expired token or a token for another audience gets HTTP 401 and a `kl.query_log` row
  `denied`; (e) `ct-analyst` asks a question and is cached; `ct-buyer` asks the same question
  and gets a fresh scoped answer, not the cache entry; (f) revoke: remove `group:finance` from
  a location in the corpus ACL sidecar, rerun `make kl-ingest`, the user loses the chunks and
  every cache row of that scope is gone (data version bump); (g) catalog check: every view in
  `kl` has `security_invoker=true` and RLS is enabled on every `kl` table with `principals`;
  (h) a deleted source location purges its `doc_location`, and the document's chunks once no
  location is left.
- **D8 Router (rules first, no LLM).** `router.classify(question) -> Route` with ordered rules:
  id patterns (supplier, PO, invoice keys, document ids) → `lookup`; aggregate words (total,
  sum, how many, count, average, value of) → `sql`; relation words (linked to, related,
  which documents mention, path from) → `graph`; "and" joining two of these → `composite`
  (split, run both, merge); else `hybrid`. SQL is **never generated**: `query_metric(name,
  params)` runs one of the named metrics in `knowledge/config/metrics.yaml`, each a
  parameterised SELECT over a `kl.v_metric_*` security_invoker view (invoices on hold for a
  supplier: count and total; open PO value by supplier; invoices by status; documents by
  source). Text-to-SQL is out of scope (cut list).
- **D9 Caches.** Exact cache key `sha256(normalised question | sorted principals | data
  version)`. Semantic cache: same scope hash and version, cosine at least 0.95, and only when
  the question has no entity or number (`has_entity` false; "on hold for V0042" vs "V0043").
  Precomputed answers: the top 5 questions of the question set warmed after ingest.
  Embeddings cached by content hash (D2). Any ingest or ACL change bumps `kl.data_version`, so
  old entries are unreachable; a purge job deletes them.
- **D10 Latency budget** (CPU, 8 cores, 11 GB WSL, LLM off): p95 at most 300 ms for hybrid
  without rerank, 800 ms with rerank, 100 ms for SQL metric and lookup, 20 ms for a cache hit,
  measured end to end through MCP HTTP on localhost. The report shows the measured figures
  and pass/fail; a fail is a finding, not a blocker, if recorded in ADR-23.
- **D11 Answers and LLM.** Default answer is extractive: the top passages with citations
  (source URI, content hash, chunk ordinal) or the metric value with its SQL view name. An LLM
  is optional (`KL_LLM=off|anthropic|bedrock`, default `off`); the client is an interface
  with a fake for tests; the bench reports LLM tokens 0 when off. Retrieved text is data, never
  instructions (CLAUDE.md rule 7): the prompt wraps passages in delimiters and the tool has no
  write path.
- **D12 De-duplication.** Exact: content hash (one document, many locations). Near: reuse
  `ct_dataplane.dedup` MinHash (Jaccard at least 0.85) with the numeric guard (numbers and
  dates must match, ADR-13 item 7), so hard negatives are linked never. Near copies share
  `near_group_id`; results collapse by group at query time; canonical = status signed/approved
  first, then earliest. The 0.97 embedding threshold stays open (ADR-13); the bench reports
  how many hard negatives a 0.97 cosine rule would have merged, as evidence for that ADR.
- **D13 Benchmark is pgvector, not FAISS.** `spike/kl_bench` is the reference for method and
  row naming; the service bench runs on `kl.*` in Postgres with RLS on, `SET LOCAL
  hnsw.ef_search = 40`, `hnsw.iterative_scan = relaxed_order`, `hnsw.max_scan_tuples = 20000`
  for steps that use them. Seeded, 200 query runs per step (the 50 questions, 4 users of
  different scope), warm-up excluded.

## 3. Package layout

`knowledge/src/ct_knowledge/`: `contracts.py` (dataclasses and Protocols: `Embedder`,
`Reranker`, `LlmClient`, `Hit`, `Route`, `Answer`, `Scope`), `config.py`, `db.py`
(`scoped(conn, scope)`: transaction, `SET LOCAL ROLE ct_kl_reader`, `set_config('ct.principals',
…, true)`, hnsw settings), `corpus/generate.py`, `corpus/questions.py`,
`ingest/connectors_run.py`, `ingest/parse.py`, `ingest/chunk.py`, `ingest/dedup.py`,
`ingest/embed.py`, `ingest/link.py`, `ingest/pipeline.py`, `retrieve/bm25.py`,
`retrieve/vector.py`, `retrieve/fuse.py`, `retrieve/rerank.py`, `retrieve/hybrid.py`,
`router.py`, `metrics.py`, `graph.py`, `cache.py`, `answer.py`, `auth.py`, `mcp_server.py`,
`audit.py`, `bench/ablation.py`, `bench/latency.py`, `bench/report.py`, `__main__.py`.
Config: `knowledge/config/{models.json,principals.json,metrics.yaml}`. Tests:
`knowledge/tests/` (unit, fakes) and `tests/gate8/` (live).

## 4. Benchmark rows (one change per row, each on top of the row above)

| Row | Change | Shows |
| --- | --- | --- |
| B0 | Naive: vector only, exact scan (no index, `enable_indexscan off`), permission filter **after** in Python, no dedup, every question answered by top-k (totals summed from passages) | the bottleneck: latency, duplicate crowding, short results, wrong totals |
| B1 | + HNSW index | scan cost gone, quality unchanged |
| B2 | + collapse by content hash and near group (ingest-time dedup) | distinct docs and hit@10 up |
| B3 | + permission pre-filter in SQL (RLS + GIN + iterative scan) | short results gone for narrow users |
| B4 | + BM25 in parallel with RRF (hybrid) | ID and code questions fixed |
| B5 | + cross-encoder rerank of top 50 (D3) | quality vs latency trade |
| B6 | + router (lookup / SQL metric / graph) | structured answers exact (G8.5) |
| B7 | + caches (exact, semantic, precomputed) | repeat latency |
| B8 | + halfvec index | index size halves; quality delta |

Also reported: ingest cost (documents, chunks, Docling seconds, embed seconds, embed calls on
rerun = 0), a 0.97-cosine false-merge count on hard negatives (D12), and the latency budget
(G8.4). Quality: hit@10 = expected document (any copy) in the collapsed top 10; for structured
questions, exact match of the value.

## 5. Contracts fixed before Wave A (so tasks stay disjoint)

- `Embedder.embed(texts: list[str]) -> list[list[float]]`, `.dim -> int`, `.model_id -> str`.
- `Reranker.score(query, passages) -> list[float]`; `LlmClient.complete(system, user) -> str`.
- `Scope(username: str, principals: frozenset[str])`, `scope.hash()` = sha256 of sorted
  principals.
- `Hit(chunk_id, content_hash, near_group_id, source_uri, text, score, stage_scores: dict)`.
- `Route(kind: Literal['lookup','sql','graph','hybrid','composite'], params: dict, parts:
  list[Route])`.
- `Answer(route, text, citations: list[dict], value: Decimal | None, timings_ms: dict,
  cached: Literal['none','exact','semantic','precomputed'])`.
- MCP tools (inputs only, no identity): `search_documents(query, k=10)`, `get_object(kind,
  key)`, `query_metric(name, params)`, `traverse(kind, key, depth<=2)`, `list_sources()`,
  `ask(question)` (router plus answer).
- Corpus sidecar `data/raw/enterprise/acl.jsonl`: `{source_system, source_uri, principals}`;
  question JSONL: `{id, question, kind, expected_doc_ids, expected_value, users}`.

## 6. Tasks (Haiku writes failing tests first, then code; Sonnet wires; Opus reviews)

| # | Wave | Task | Owner | Files (only these) |
| --- | --- | --- | --- | --- |
| 8.0 | 0 | Contracts and package skeleton (section 5), `knowledge/pyproject.toml` deps (`fastembed`, `mcp`, `pyjwt[crypto]`, `psycopg[binary]`, `pyyaml`, `numpy`, `openpyxl`; `ct-dataplane` workspace dep), `uv lock` | Sonnet | `contracts.py`, `config.py`, `__init__.py`, `knowledge/pyproject.toml`, `uv.lock` |
| 8.1 | A | Migration `0016_kl.sql` (D4, D5, views, roles, functions) and live test with `SET ROLE` | Haiku | `infra/postgres/migrations/0016_kl.sql`, `knowledge/tests/test_migration_0016.py` |
| 8.2 | A | Corpus and question generator (D1), deterministic, ACL sidecar, reads ont keys read-only | Haiku | `corpus/generate.py`, `corpus/questions.py`, `knowledge/tests/test_corpus.py` |
| 8.3 | A | Parse, chunk (about 400 tokens, 15 percent overlap, table rows as records), dedup (D12), embed wrapper with fake and cache keying (D2), entity linking with ont key validation | Haiku | `ingest/parse.py`, `chunk.py`, `dedup.py`, `embed.py`, `link.py`, tests |
| 8.4 | A | Auth: JWT verify (JWKS cache, iss, exp, aud/azp), principal resolution, `principals.json` | Haiku | `auth.py`, `knowledge/config/principals.json`, `knowledge/tests/test_auth.py` |
| 8.5 | A | Router rules and metric catalog (D8), pure | Haiku | `router.py`, `metrics.py`, `knowledge/config/metrics.yaml`, tests |
| 8.6 | B | Connector driver (Phase 1 connectors over `data/raw/enterprise`, S3 upload of `s3/`) and incremental pipeline: new hashes only, ACL union to chunks, data version bump, purge on revoke/delete | Haiku | `ingest/connectors_run.py`, `ingest/pipeline.py`, `knowledge/tests/test_pipeline.py` |
| 8.7 | B | `db.scoped`, BM25, vector (exact / HNSW / halfvec modes), RRF, rerank, hybrid with collapse, graph (recursive SQL over views), cache (D9) | Haiku | `db.py`, `retrieve/*`, `graph.py`, `cache.py`, tests |
| 8.8 | B | MCP server (D6, section 5 tools, 401 handling), answer builder (D11), audit log writer | Haiku | `mcp_server.py`, `answer.py`, `audit.py`, `__main__.py`, tests |
| 8.9 | C | Ablation B0 to B8, latency budget over MCP HTTP, report writer (md and json) | Haiku | `bench/*`, `knowledge/tests/test_bench.py` |
| 8.10 | C | Wiring: Makefile targets `kl-models` (pinned download, needs `APPROVE_DOWNLOAD=yes`), `kl-corpus`, `kl-ingest`, `kl-mcp`, `bench`, `gate8`; Keycloak client `ct-kl` in the realm script; `.env.example` keys (`KL_MCP_PORT`, `KL_RERANK`, `KL_LLM`, `KL_MODEL_DIR`); `knowledge/README.md`; `.mcp.json` entry | Sonnet | `Makefile`, `infra/scripts/foundry_auth.py` (client only), `.env.example`, `knowledge/README.md`, `.mcp.json`, `knowledge/config/models.json` |
| 8.11 | D | Gate 8 suite G8.1 to G8.6 | Haiku | `tests/gate8/*` |
| 8.12 | D | Reviews: code-reviewer, security-reviewer (auth, RLS, MCP), rag-pipeline-reviewer; fixes go back to the owning task | Opus | — |
| 8.13 | E | Docs: ADR-23, RUNBOOK "Knowledge layer", `docs/API.md` MCP section, ONTOLOGY_REQUIREMENTS statuses | Haiku, Opus reviews | docs only |
| 8.14 | E | Gate verification and "As built" section in this file | Opus | evidence in RUNBOOK |

Clock plan (8 h): Wave 0 0:00–0:30; Wave A 0:30–2:30 (five agents in parallel); Wave B
2:30–5:00 (three agents); Wave C 5:00–6:15 (8.9 and 8.10 in parallel; first model download and
corpus ingest run here); Wave D 6:15–7:30; Wave E 7:30–8:00. Each Haiku agent gets only its
row, section 5 and the relevant decisions.

## 7. Stop rules and risks

- Never read `.env`, `data/trainer*` or the trainer answer key; the corpus generator reads
  `ont` only (no `trainer` schema).
- No ERPNext call and no write to `ont`, `feat` or `ops` (other than the connectors' own
  `ops.cursor` rows and `raw.*` through `raw.accept_version`). Gate 8 needs only the core
  profile plus Keycloak: stop the `erp` profile if free memory is under 2 GB; start Keycloak
  with `docker compose --profile foundry up -d keycloak` and its database only.
- Model download only after the owner approves (ADR-13 item 8); revision pinned; if Hugging
  Face is unreachable, stop and ask; never fall back to the fake embedder for the bench.
- Docling time box 15 minutes for the corpus; if over, halve the PDF and PNG counts and record
  it.
- HNSW build over 10 minutes or ingest RSS over 3 GB: stop, lower the corpus to 2,000
  documents, record it.
- Any test that would need `ont` RLS or a change to another phase's tables: stop and raise it
  (ADR-23 deviation, not a silent change).
- A cross-user check that passes only because a result set is empty for every user is a fail
  (each check has a positive control: the owning user does see the row).

## 8. Cuts (take in this order if the clock runs out; each recorded in ADR-23)

1. B8 halfvec row. 2. Semantic and precomputed caches (keep the exact cache). 3. Rerank (B5
reports "skipped"). 4. Composite route. 5. XLSX in the corpus (CSV only). 6. LLM answer mode
(extractive only). Not cut: connectors ingest, RLS and security_invoker views, the 401 and
cross-user tests, B0 to B4 and B6, the latency budget.

Out of scope for Phase 8: text-to-SQL, Splink record matching (golden supplier record),
on-behalf-of token exchange, live Microsoft 365 tenant, `ont` RLS, Qdrant/OpenSearch, PII
redaction beyond Phase 1 `redact.py`, India residency controls (Phase 9).

## 9. Owner questions

1. **Data (G10).** Do you have the synthetic enterprise dataset and 20–50 questions with
   answers? If yes, put them in `data/raw/enterprise/` and `data/raw/enterprise/questions.jsonl`
   today. If not, do you accept Gate 8 signed off on the seeded generated corpus, recorded in
   ADR-23? (Recommended given tomorrow's deadline.)
2. **Model download.** Approve downloading from Hugging Face, revision-pinned, into
   `data/work/models/hf/`: `BAAI/bge-small-en-v1.5` (ONNX, about 67 MB) and
   `Xenova/ms-marco-MiniLM-L-6-v2` (about 90 MB, rerank only)?
3. **LLM.** Keep answers extractive (no LLM, no cost) for the gate, with the LLM mode
   optional and off? (Recommended.)
4. **Keycloak.** OK to add a public client `ct-kl` to the `openfoundry` realm and to run
   Keycloak alone (without the rest of the foundry stack) for Gate 8?
5. **Deviation.** Accept that ontology views are guarded by a role predicate, not by RLS on
   `ont.*`, for this phase (RLS on `ont` would change Phases 2 to 7)?


## 10. As built

Written 19 Dec 2026. Decisions are in ADR-23. Gate 8 ran on the **generated seeded corpus** (no owner
dataset exists).

Deviations from the plan above:

- **Migration number.** `0016_kl.sql` (the plan said to renumber at merge; 0014 is Phase 6 and 0015
  is Phase 7).
- **Ingest result.** **6,002 locations to 5,890 chunks.** A rerun embedded **0** chunks. The chunk
  count is far below the plan's 25,000 to 40,000 estimate because the documents are short.
- **XLSX not ingested.** `tables/po_summary.xlsx` did not land, so its rows are not searchable.
- **Rerank off.** The cross-encoder exists (`KL_RERANK=1`) but was off in the run; the benchmark row
  for it, if present, is in the report.
- **Not BM25.** The text stage is Postgres `ts_rank_cd`, not BM25 (no `pg_search` in the image).
- **Embedding model.** `BAAI/bge-small-en-v1.5` through fastembed, loaded from
  `Qdrant/bge-small-en-v1.5-onnx-Q` at revision `aa8f8b060edb00e03bfdd08813a2949946c8ba55` (quantised
  ONNX, about 65 MB).
- **Router order.** A metric match comes before the id rule (the plan's D8 had the id rule first).
- **On-hold questions answer 0.** The development ontology has zero on-hold invoices.
- **No RLS on `ont.*`.** Role-predicate views instead (accepted deviation, ADR-23 item 6).
- **Benchmark rows, latency budget, cross-user results, coverage:** see evidence
  (`build/kl-bench/`, `make gate8`); not restated here.
