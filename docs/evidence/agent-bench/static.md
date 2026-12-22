# Agent benchmark: static context sizes

Generated 2026-12-22T05:26:51+00:00. ESTIMATE: characters divided by 4, rounded up. Not a tokenizer count.

## Size per arm

| Arm | System and schema (est. tokens) | Tool definitions (est. tokens) | Knowledge (est. tokens) | Total (est. tokens) | Total characters |
| --- | ---: | ---: | ---: | ---: | ---: |
| A: raw data and docs | 207 | 336 | 85,341 | 85,883 | 343,531 |
| B: ontology tools | 207 | 214 | 729 | 1,149 | 4,595 |

## Ontology against raw (positive means the ontology arm is smaller)

| Measure | Saved |
| --- | ---: |
| Total estimated tokens | 98.7 % |
| Total characters | 98.7 % |
| Knowledge to learn | 99.1 % |
| Tool definitions | 36.3 % |

## Gate 8 figures (copied, not measured by this run)

| Row | Structured accuracy | p50 ms | p95 ms | What it is |
| --- | ---: | ---: | ---: | --- |
| B0 | 0.00 | 65.20 | 98.18 | naive vector baseline (exact scan, top 10) |
| B6 | 1.00 | 92.17 | 1,257.89 | router: lookup, SQL metric, graph, hybrid |
| B7 | 1.00 | 4.09 | 6.04 | router plus caches (exact, semantic, precomputed) |

| Route | Calls | p50 ms | p95 ms | Verdict |
| --- | ---: | ---: | ---: | --- |
| hybrid | 88 | 105.85 | 127.94 | PASS |
| sql | 60 | 103.23 | 145.60 | FAIL |
| lookup | 52 | 80.35 | 101.69 | FAIL |
| graph | 20 | 716.73 | 784.41 | NO BUDGET (D10 sets none for this route) |
| cache hit | 220 | 25.22 | 36.33 | FAIL |

## Notes

- Static sizes are what each arm must read in order to answer, not what a live run spends. The live run measures the tokens actually sent.
- Arm A's knowledge is every visible column in raw, stg, ont, ops and feat plus every docs/*.md page, so its size is an upper bound on what a raw agent would read.
- Gate 8 figures are copied from docs/evidence/gate8/bench.json. Its B0 row is a naive vector baseline over documents, not this arm A, and its route latencies are measured through the HTTP server, not in process.

Sources:

- questions: data/raw/enterprise/questions.jsonl
- measured: docs/evidence/gate8/bench.json
- metrics: knowledge/config/metrics.yaml
- docs: docs/*.md
- surface: information_schema.columns as role ct_assistant, schemas raw, stg, ont, ops, feat
