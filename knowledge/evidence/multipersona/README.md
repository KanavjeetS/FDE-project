# Four-persona served HTTP integration diagnostic

This is a synthetic local check, not a rerun of the historical Gate 8 corpus, an
external-IDP test, or evidence of production multi-tenancy. Four locally signed users
exercise the actual MCP HTTP handler, restricted relational views, pool, cache and
database audit writer. Three user roles have access to fixture ontology records; one
user lacks access. Two allowed users share a finance role and group but retain distinct
cache-scope hashes. The denied user and genuinely absent records must yield count zero
and an object not-found response. A bad cryptographic signer and an attempt to pass an
extra scope argument are also refused. The separate oracle test rejects incorrect
counts, mismatched scope and cache-state substitutions.

Frozen protocol: [protocol.json](protocol.json).
Source tested: `0411e038b5982d032ded1f0d7a4ecae754abb944`.
The [raw receipt](pg16-native-0411e03.json) contains every wall-clock observation,
source/protocol hashes and test counts. Native result: 2/2 passed (4.59 s), 256/256
gold answers, 128 distinct cache keys, all 256 expected per-user/question outcome
audit rows, both intentional denial controls, and zero error audit rows.

| Path (32 observations / cell) | Sequential p50 / p95 (ms) | Four concurrent clients p50 / p95 (ms) |
|---|---:|---:|
| Lookup cold | 8.293 / 10.810 | 28.877 / 36.711 |
| Lookup warm | 6.244 / 9.458 | 20.865 / 25.297 |
| SQL count cold | 8.178 / 19.513 | 26.267 / 38.988 |
| SQL count warm | 5.977 / 8.593 | 20.830 / 139.392 |

The adverse warm SQL tail is important: concurrency increases request latency even
when cached. This one run does not establish which bottleneck caused that tail or
show a percentile SLO under sustained load. Peak four is client-observed overlap,
not a direct measurement of parallel database execution. The cohorts use disjoint
fixtures, and the sequential arm precedes the concurrent arm. No latency gate was
predeclared, and pooling remains off by default.

To reproduce on a quiet machine with the locked Python environment, PostgreSQL
binaries and pgvector installed, from the repository root:

```sh
CT_KL_CACHE_NATIVE=1 CT_KL_MULTIPERSONA=1 \
  uv run pytest -qs knowledge/tests/test_multipersona_served.py
```

On restricted kernels without local Unix-socket binding, the fixture may opt into
its existing SCRAM-protected loopback-only cluster using `CT_KL_CACHE_LOOPBACK=1`.
Never supply an existing database or production credentials.
