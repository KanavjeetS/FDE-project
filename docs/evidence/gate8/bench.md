# Knowledge layer benchmark (Gate 8)

Generated 2026-12-20T09:56:53+00:00 by `python -m ct_knowledge.bench.report`. Measured on the local dev stack (pgvector Postgres, Keycloak, CPU). LLM off: every answer is extractive, LLM tokens 0. Figures are measured unless marked otherwise.

## Setup

- Data version 1: 5692 documents, 5890 chunks, 6002 locations (seeded generated corpus, not the owner's data; ADR-23).
- Questions: 50 (kinds: graph 5, lookup 10, permission 5, structured 10, unstructured 20). Users: ct-admin, ct-ap-clerk, ct-buyer, ct-analyst. 200 question-user runs per row.
- Top k = 10, pool = 50. Embedder BAAI/bge-small-en-v1.5 (384 dimensions). Reranker: absent (B5 skipped).
- Expected document ids with at least one indexed copy: 142 of 142.
- hit@10: an expected document is in the top 10 distinct documents (allowed users only). MRR: reciprocal rank of the first expected document. coverage@10: expected documents found in the top 10, divided by min(expected, 10). leaks: a user who may not read a document got it back. Structured accuracy: the value equals the expected EUR total.

## Ablation (B0 to B8)

| Row | Change | p50 ms | p95 ms | hit@10 | MRR | coverage@10 | distinct docs top 10 | short results | leaks | structured acc. | index bytes | embed calls | LLM tokens | cache |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| B0 | Naive: exact vector scan, permission filter after the search, no dedup, top 10 | 53.598 | 86.639 | 0.149 | 0.076 | 0.089 | 2.79 | 192 of 200 | 0 of 86 | 0 (0/40) | 0 | 200 | 0 | none 200 |
| B1 | + HNSW index | 29.202 | 57.632 | 0.149 | 0.076 | 0.089 | 2.8 | 192 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B2 | + collapse by near group and content hash (pool 50, after the search) | 21.911 | 29.979 | 0.162 | 0.078 | 0.09 | 4.815 | 120 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B3 | + permission pre-filter in SQL (RLS, GIN, iterative HNSW scan) | 26.617 | 44.213 | 0.176 | 0.079 | 0.092 | 9.62 | 21 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B4 | + BM25 with reciprocal rank fusion (hybrid) | 31.604 | 47.568 | 0.189 | 0.093 | 0.105 | 9.62 | 21 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B5 | + cross-encoder rerank of the top 50 | SKIPPED: reranker model not in KL_MODEL_DIR; its download needs APPROVE_DOWNLOAD=yes |  |  |  |  |  |  |  |  |  |  |  |  |
| B6 | + router (lookup, SQL metric, graph, hybrid) | 44.748 | 894.406 | 0.351 | 0.168 | 0.272 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 10248192 | 88 | 0 | none 200 |
| B7 | + caches (exact, semantic, precomputed) | 4.6 | 6.294 | 0.351 | 0.168 | 0.272 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 10248192 | 0 | 0 | exact 180, precomputed 20 |
| B8 | + halfvec expression index | 4.495 | 7.075 | 0.351 | 0.168 | 0.272 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 5865472 | 0 | 0 | exact 180, precomputed 20 |

Row notes: B0 to B2 run as the owner role and filter after the search (no RLS); B3 onward run as the reader role with RLS. B6 onward answer structured questions from SQL metrics, and lookup questions with the documents linked to the record they name (the record itself is not a passage, so B6 to B8 would otherwise miss every lookup). That credit is not what the served lookup route returns (it returns the record only): B6 to B8 lookup pairs show whether the expected document is linked to the named record, and their latency includes one graph read per record. B7 and B8 report the repeat pass (served from the cache); their cold first pass is in `bench.json` as cold_p50_ms and cold_p95_ms. A structured answer in B0 to B5 is the sum of EUR amounts in the returned passages.

## Latency budget (G8.4, D10, MCP HTTP on loopback)

Cold pass: 111.719 ms p50, 770.555 ms p95 over 200 calls. Repeat pass: 30.482 ms p50, 40.536 ms p95, 200 served from cache. Failed requests: 0.

| Route | n | p50 ms | p95 ms | budget p95 ms | server route p50 | server retrieve p50 | server retrieve p95 | verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| hybrid | 88 | 118.733 | 155.34 | 300 | 0.11 | 57.423 | 78.016 | PASS |
| sql | 40 | 110.404 | 144.459 | 100 | 0.094 | 36.502 | 83.291 | FAIL |
| lookup | 52 | 94.012 | 118.819 | 100 | 0.109 | 38.08 | 58.798 | FAIL |
| graph | 20 | 770.555 | 873.25 | n/a | 0.085 | 713.724 | 815.805 | NO BUDGET (D10 sets none for this route) |
| cache hit | 200 | 30.482 | 40.536 | 20 | n/a | n/a | n/a | FAIL |

Per-stage figures (server timings for each cold-pass call, p50 and p95). retrieve includes its embed, sql, lookup, graph and rerank parts, so those rows break it down. serialise_and_transport is the client total less the token check and the server's cache, route, retrieve and answer stages: it is not timed on its own (it holds the MCP framework, JSON encoding and the loopback round trip). The audit row is written after the reply and is not in these figures.

| Route | Stage | n | p50 ms | p95 ms |
| --- | --- | ---: | ---: | ---: |
| hybrid | token_check | 88 | 0.651 | 1.14 |
| hybrid | cache | 88 | 53.408 | 66.429 |
| hybrid | route | 88 | 0.11 | 0.172 |
| hybrid | retrieve | 88 | 57.423 | 78.016 |
| hybrid | embed | 88 | 14.651 | 18.87 |
| hybrid | sql | 88 | 23.702 | 42.113 |
| hybrid | answer | 88 | 0.089 | 0.141 |
| hybrid | serialise_and_transport | 88 | 6.992 | 10.05 |
| sql | token_check | 40 | 0.775 | 1.442 |
| sql | cache | 40 | 50.87 | 64.668 |
| sql | route | 40 | 0.094 | 0.175 |
| sql | retrieve | 40 | 36.502 | 83.291 |
| sql | sql | 40 | 10.108 | 66.356 |
| sql | answer | 40 | 0.041 | 0.075 |
| sql | serialise_and_transport | 40 | 7.468 | 10.137 |
| lookup | token_check | 52 | 0.682 | 1.269 |
| lookup | cache | 52 | 47.816 | 65.071 |
| lookup | route | 52 | 0.109 | 0.195 |
| lookup | retrieve | 52 | 38.08 | 58.798 |
| lookup | lookup | 52 | 22.185 | 32.79 |
| lookup | answer | 52 | 0.048 | 0.079 |
| lookup | serialise_and_transport | 52 | 6.804 | 10.045 |
| graph | token_check | 20 | 0.849 | 1.557 |
| graph | cache | 20 | 46.733 | 64.183 |
| graph | route | 20 | 0.085 | 0.164 |
| graph | retrieve | 20 | 713.724 | 815.805 |
| graph | graph | 20 | 702.262 | 801.571 |
| graph | answer | 20 | 0.021 | 0.027 |
| graph | serialise_and_transport | 20 | 7.155 | 9.395 |
| hybrid | rerank | 0 | not run | not run |

Overall latency verdict: **FAIL**. The LLM stage is off (0 ms).

## Near-duplicate guard at 0.97 cosine (D12)

Hard negatives checked: 200. A 0.97 cosine rule would merge 200 of them with their nearest document; the numeric guard keeps 200 of those apart. a hard negative differs from its source by one number or date; the numeric guard (ADR-13 item 7) keeps those apart, the cosine-only rule would merge them.
