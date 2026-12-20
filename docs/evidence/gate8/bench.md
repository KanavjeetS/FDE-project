# Knowledge layer benchmark (Gate 8)

Generated 2026-12-20T08:38:30+00:00 by `python -m ct_knowledge.bench.report`. Measured on the local dev stack (pgvector Postgres, Keycloak, CPU). LLM off: every answer is extractive, LLM tokens 0. Figures are measured unless marked otherwise.

## Setup

- Data version 1: 5692 documents, 5890 chunks, 6002 locations (seeded generated corpus, not the owner's data; ADR-23).
- Questions: 50 (kinds: graph 5, lookup 10, permission 5, structured 10, unstructured 20). Users: ct-admin, ct-ap-clerk, ct-buyer, ct-analyst. 200 question-user runs per row.
- Top k = 10, pool = 50. Embedder BAAI/bge-small-en-v1.5 (384 dimensions). Reranker: absent (B5 skipped).
- Expected document ids with at least one indexed copy: 142 of 142.
- hit@10: an expected document is in the top 10 distinct documents (allowed users only). MRR: reciprocal rank of the first expected document. coverage@10: expected documents found in the top 10, divided by min(expected, 10). leaks: a user who may not read a document got it back. Structured accuracy: the value equals the expected EUR total.

## Ablation (B0 to B8)

| Row | Change | p50 ms | p95 ms | hit@10 | MRR | coverage@10 | distinct docs top 10 | short results | leaks | structured acc. | index bytes | embed calls | LLM tokens | cache |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| B0 | Naive: exact vector scan, permission filter after the search, no dedup, top 10 | 79.374 | 145.228 | 0.149 | 0.076 | 0.089 | 2.79 | 192 of 200 | 0 of 86 | 0 (0/40) | 0 | 200 | 0 | none 200 |
| B1 | + HNSW index | 34.188 | 53.794 | 0.149 | 0.076 | 0.089 | 2.8 | 192 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B2 | + collapse by near group and content hash (pool 50, after the search) | 36.519 | 100.517 | 0.162 | 0.078 | 0.09 | 4.815 | 120 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B3 | + permission pre-filter in SQL (RLS, GIN, iterative HNSW scan) | 54.944 | 123.321 | 0.176 | 0.079 | 0.092 | 9.62 | 21 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B4 | + BM25 with reciprocal rank fusion (hybrid) | 59.218 | 142.087 | 0.189 | 0.093 | 0.105 | 9.62 | 21 of 200 | 0 of 86 | 0 (0/40) | 10248192 | 200 | 0 | none 200 |
| B5 | + cross-encoder rerank of the top 50 | SKIPPED: reranker model not in KL_MODEL_DIR; its download needs APPROVE_DOWNLOAD=yes |  |  |  |  |  |  |  |  |  |  |  |  |
| B6 | + router (lookup, SQL metric, graph, hybrid) | 64.215 | 1394.507 | 0.095 | 0.044 | 0.095 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 10248192 | 88 | 0 | none 200 |
| B7 | + caches (exact, semantic, precomputed) | 7.885 | 16.061 | 0.095 | 0.044 | 0.095 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 10248192 | 0 | 0 | exact 180, precomputed 20 |
| B8 | + halfvec expression index | 9.861 | 24.915 | 0.095 | 0.044 | 0.095 | 9.739 | 9 of 88 | 0 of 86 | 1 (40/40) | 5865472 | 0 | 0 | exact 180, precomputed 20 |

Row notes: B0 to B2 run as the owner role and filter after the search (no RLS); B3 onward run as the reader role with RLS. B6 onward answer structured questions from SQL metrics. B7 and B8 report the repeat pass (served from the cache); their cold first pass is in `bench.json` as cold_p50_ms and cold_p95_ms. A structured answer in B0 to B5 is the sum of EUR amounts in the returned passages.

## Latency budget (G8.4, D10, MCP HTTP on loopback)

Cold pass: 204.423 ms p50, 1315.591 ms p95 over 200 calls. Repeat pass: 49.278 ms p50, 88.502 ms p95, 200 served from cache. Failed requests: 0.

| Route | n | p50 ms | p95 ms | budget p95 ms | server route p50 | server retrieve p50 | server retrieve p95 | verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| hybrid | 88 | 207.067 | 488.435 | 300 | 0.137 | 97.068 | 258.731 | FAIL |
| sql | 40 | 162.654 | 295.819 | 100 | 0.13 | 79.476 | 158.955 | FAIL |
| lookup | 52 | 204.423 | 480.488 | 100 | 0.165 | 76.996 | 185.473 | FAIL |
| graph | 20 | 1315.591 | 1704.471 | n/a | 0.121 | 1230.453 | 1625.398 | NO BUDGET (D10 sets none for this route) |
| cache hit | 200 | 49.278 | 88.502 | 20 | n/a | n/a | n/a | FAIL |

Overall latency verdict: **FAIL**. The LLM stage is off (0 ms). The stage columns come from the server's own timings: route and retrieve. The rest of the request (auth, audit row, answer text, serialisation) is in the client-side total.

## Near-duplicate guard at 0.97 cosine (D12)

Hard negatives checked: 200. A 0.97 cosine rule would merge 200 of them with their nearest document; the numeric guard keeps 200 of those apart. a hard negative differs from its source by one number or date; the numeric guard (ADR-13 item 7) keeps those apart, the cosine-only rule would merge them.
