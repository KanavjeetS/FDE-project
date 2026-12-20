# Knowledge layer benchmark (Gate 8)

Generated 2026-12-20T13:04:17+00:00 by `python -m ct_knowledge.bench.report`. Measured on the local dev stack (pgvector Postgres, Keycloak, CPU). LLM off: every answer is extractive, LLM tokens 0. Figures are measured unless marked otherwise.

## Setup

- Data version 3: 5665 documents, 5868 chunks, 6002 locations (seeded generated corpus, not the owner's data; ADR-23).
- Questions: 55 (kinds: graph 5, lookup 10, permission 5, structured 15, unstructured 20). Users: ct-admin, ct-ap-clerk, ct-buyer, ct-analyst. 220 question-user runs per row.
- Top k = 10, pool = 50. Embedder BAAI/bge-small-en-v1.5 (384 dimensions). Reranker: absent (B5 skipped).
- Expected document ids with at least one indexed copy: 136 of 136.
- hit@10: an expected document is in the top 10 distinct documents (allowed users only). MRR: reciprocal rank of the first expected document. coverage@10: expected documents found in the top 10, divided by min(expected, 10). leaks: a user who may not read a document got it back. Structured accuracy: the value equals the expected EUR total.

## Ablation (B0 to B8)

| Row | Change | p50 ms | p95 ms | hit@10 | MRR | coverage@10 | distinct docs top 10 | short results | leaks | structured acc. | index bytes | embed calls | LLM tokens | cache |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| B0 | Naive: exact vector scan, permission filter after the search, no dedup, top 10 | 65.205 | 98.184 | 0.13 | 0.101 | 0.068 | 2.659 | 209 of 220 | 0 of 91 | 0 (0/60) | 0 | 220 | 0 | none 220 |
| B1 | + HNSW index | 22.769 | 35.346 | 0.13 | 0.101 | 0.068 | 2.823 | 209 of 220 | 0 of 91 | 0 (0/60) | 20340736 | 220 | 0 | none 220 |
| B2 | + collapse by near group and content hash (pool 50, after the search) | 26.23 | 44.528 | 0.174 | 0.106 | 0.099 | 4.864 | 149 of 220 | 0 of 91 | 0 (0/60) | 20340736 | 220 | 0 | none 220 |
| B3 | + permission pre-filter in SQL (RLS, GIN, iterative HNSW scan) | 27.892 | 39.448 | 0.174 | 0.106 | 0.099 | 9.477 | 39 of 220 | 0 of 91 | 0 (0/60) | 20340736 | 220 | 0 | none 220 |
| B4 | + BM25 with reciprocal rank fusion (hybrid) | 34.799 | 54.746 | 0.174 | 0.118 | 0.099 | 9.477 | 39 of 220 | 0 of 91 | 0 (0/60) | 20340736 | 220 | 0 | none 220 |
| B5 | + cross-encoder rerank of the top 50 | SKIPPED: reranker model not in KL_MODEL_DIR; its download needs APPROVE_DOWNLOAD=yes |  |  |  |  |  |  |  |  |  |  |  |  |
| B6 | + router (lookup, SQL metric, graph, hybrid) | 92.169 | 1257.892 | 0.232 | 0.117 | 0.217 | 8.818 | 28 of 88 | 0 of 91 | 1 (60/60) | 20340736 | 88 | 0 | none 220 |
| B7 | + caches (exact, semantic, precomputed) | 4.092 | 6.043 | 0.232 | 0.117 | 0.217 | 8.818 | 28 of 88 | 0 of 91 | 1 (60/60) | 20340736 | 0 | 0 | exact 200, precomputed 20 |
| B8 | + halfvec expression index | 4.209 | 5.571 | 0.232 | 0.117 | 0.217 | 8.364 | 32 of 88 | 0 of 91 | 1 (60/60) | 11624448 | 0 | 0 | exact 200, precomputed 20 |

Row notes: B0 to B2 run as the owner role and filter after the search (no RLS); B3 onward run as the reader role with RLS. B6 onward answer structured questions from SQL metrics, and lookup questions with the documents linked to the record they name (the record itself is not a passage, so B6 to B8 would otherwise miss every lookup). That credit is not what the served lookup route returns (it returns the record only): B6 to B8 lookup pairs show whether the expected document is linked to the named record, and their latency includes one graph read per record. B7 and B8 report the repeat pass (served from the cache); their cold first pass is in `bench.json` as cold_p50_ms and cold_p95_ms. A structured answer in B0 to B5 is the sum of EUR amounts in the returned passages.

## Latency budget (G8.4, D10, MCP HTTP on loopback)

Cold pass: 103.349 ms p50, 710.56 ms p95 over 220 calls. Repeat pass: 25.221 ms p50, 36.331 ms p95, 220 served from cache. Failed requests: 0.

| Route | n | p50 ms | p95 ms | budget p95 ms | server route p50 | server retrieve p50 | server retrieve p95 | verdict |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| hybrid | 88 | 105.85 | 127.941 | 300 | 0.101 | 52.302 | 63.993 | PASS |
| sql | 60 | 103.233 | 145.604 | 100 | 0.074 | 60.539 | 94.858 | FAIL |
| lookup | 52 | 80.354 | 101.687 | 100 | 0.094 | 34.324 | 44.077 | FAIL |
| graph | 20 | 716.734 | 784.407 | n/a | 0.068 | 673.446 | 748.279 | NO BUDGET (D10 sets none for this route) |
| cache hit | 220 | 25.221 | 36.331 | 20 | n/a | n/a | n/a | FAIL |

Per-stage figures (server timings for each cold-pass call, p50 and p95). retrieve includes its embed, sql, lookup, graph and rerank parts, so those rows break it down. serialise_and_transport is the client total less the token check and the server's cache, route, retrieve and answer stages: it is not timed on its own (it holds the MCP framework, JSON encoding and the loopback round trip). The audit row is written after the reply and is not in these figures.

| Route | Stage | n | p50 ms | p95 ms |
| --- | --- | ---: | ---: | ---: |
| hybrid | token_check | 88 | 0.634 | 1.115 |
| hybrid | cache | 88 | 46.042 | 55.499 |
| hybrid | route | 88 | 0.101 | 0.173 |
| hybrid | retrieve | 88 | 52.302 | 63.993 |
| hybrid | embed | 88 | 13.098 | 17.023 |
| hybrid | sql | 88 | 23.152 | 30.989 |
| hybrid | answer | 88 | 0.076 | 0.112 |
| hybrid | serialise_and_transport | 88 | 6.712 | 8.244 |
| sql | token_check | 60 | 0.557 | 1.187 |
| sql | cache | 60 | 36.569 | 47.904 |
| sql | route | 60 | 0.074 | 0.123 |
| sql | retrieve | 60 | 60.539 | 94.858 |
| sql | sql | 60 | 47.616 | 82.966 |
| sql | answer | 60 | 0.037 | 0.058 |
| sql | serialise_and_transport | 60 | 5.235 | 7.512 |
| lookup | token_check | 52 | 0.572 | 1.226 |
| lookup | cache | 52 | 37.793 | 48.799 |
| lookup | route | 52 | 0.094 | 0.151 |
| lookup | retrieve | 52 | 34.324 | 44.077 |
| lookup | lookup | 52 | 21.008 | 27.779 |
| lookup | answer | 52 | 0.041 | 0.08 |
| lookup | serialise_and_transport | 52 | 5.689 | 8.953 |
| graph | token_check | 20 | 0.534 | 1.106 |
| graph | cache | 20 | 34.314 | 43.476 |
| graph | route | 20 | 0.068 | 0.096 |
| graph | retrieve | 20 | 673.446 | 748.279 |
| graph | graph | 20 | 660.523 | 731.318 |
| graph | answer | 20 | 0.02 | 0.039 |
| graph | serialise_and_transport | 20 | 4.809 | 7.617 |
| hybrid | rerank | 0 | not run | not run |

Overall latency verdict: **FAIL**. The LLM stage is off (0 ms).

## Near-duplicate guard at 0.97 cosine (D12)

Hard negatives checked: 200. A 0.97 cosine rule would merge 198 of them with their nearest document; the numeric guard keeps 198 of those apart. a hard negative differs from its source by one number or date; the numeric guard (ADR-13 item 7) keeps those apart, the cosine-only rule would merge them.
