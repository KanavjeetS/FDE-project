"""
Knowledge-layer micro-benchmark: "show the bottleneck first, then the impact".

Synthetic and seeded (numpy and the SQL table are both generated from SEED), so a
re-run on the same machine reproduces every count and value; latencies vary with
the machine and its load.

What it measures, one change at a time (an ablation), on one CPU core per query:
  A. Exact scan of every chunk, permission filter after the scan, exact-hash dedup at query time
  B. Approximate index (HNSW) over every chunk, filter after, exact-hash dedup at query time
  C. Ingest-time dedup (exact hash + near-duplicate collapse), HNSW, filter after
  D. Ingest-time dedup + filter first (per-permission index partitions) + HNSW
  E. D with int8 scalar quantisation
plus:
  - a narrow-permission scenario (user can see 1/64 of the corpus) to show
    post-filter starvation, i.e. "filter after search returns too few results";
  - hard negatives: distinct documents that are near-copies with one fact changed
    (cosine ~0.98), to measure false merges by embedding-threshold dedup;
  - corpus-size scaling of exact scan vs HNSW.

Indexes are FAISS, in-process. pgvector adds planning, row-level-security filtering
and a network hop, so absolute numbers there will be higher; the shape holds.
Vectors are synthetic (clustered on topic centres): latency and size are real
measurements, recall is indicative only.
Illustrations that are arithmetic, not measurement, are written to
results["illustrations"].
"""
from __future__ import annotations

import hashlib
import json
import os
import time

import duckdb
import faiss
import numpy as np
import pandas as pd

SEED = 7
DIM = 384
N_UNIQUE = 250_000          # unique documents (chunks) across all sources
EXACT_DUP_RATE = 0.30       # same file copied to SharePoint + S3 + local share
NEAR_DUP_RATE = 0.15        # re-saved versions, exported PDFs (same content)
N_HARD_NEG = 2_000          # different documents that differ by one fact (cos ~0.98)
N_TOPICS = 2_000
N_DEPTS = 8                 # broad permission groups (department)
N_FINE = 64                 # narrow permission groups (project / team)
N_QUERIES = 400
WARMUP = 20
K = 10
POST_FILTER_FETCH_EXACT = 200
POST_FILTER_FETCH_ANN = 40  # like pgvector's default hnsw.ef_search = 40
NEAR_DUP_SIM = 0.97

CORES = os.cpu_count() or 1
rng = np.random.default_rng(SEED)
results: dict = {}


def normalise(x: np.ndarray) -> np.ndarray:
    return (x / np.linalg.norm(x, axis=1, keepdims=True)).astype("float32")


def ms(xs, p):
    return round(float(np.percentile(np.asarray(xs) * 1000.0, p)), 3)


def noise(n, scale):
    return scale * rng.standard_normal((n, DIM)) / np.sqrt(DIM)


def hnsw(vectors, m=32, ef_c=80, ef_s=64, sq=False):
    faiss.omp_set_num_threads(CORES)
    if sq:
        idx = faiss.IndexHNSWSQ(DIM, faiss.ScalarQuantizer.QT_8bit, m, faiss.METRIC_INNER_PRODUCT)
        idx.train(vectors)
    else:
        idx = faiss.IndexHNSWFlat(DIM, m, faiss.METRIC_INNER_PRODUCT)
    idx.hnsw.efConstruction = ef_c
    idx.add(vectors)
    idx.hnsw.efSearch = ef_s
    faiss.omp_set_num_threads(1)
    return idx


def flat(vectors):
    f = faiss.IndexFlatIP(DIM)
    f.add(vectors)
    return f


def size_mb(index):
    return round(len(faiss.serialize_index(index)) / 1e6, 1)


# ------------------------------------------------------------------ corpus
centres = normalise(rng.standard_normal((N_TOPICS, DIM)))
topic_dept = rng.integers(0, N_DEPTS, N_TOPICS)

topic = rng.integers(0, N_TOPICS, N_UNIQUE)
uniq = normalise(centres[topic] + noise(N_UNIQUE, 1.0))
hn_src = rng.integers(0, N_UNIQUE, N_HARD_NEG)
hard_neg = normalise(uniq[hn_src] + noise(N_HARD_NEG, 0.2))     # distinct docs, cos ~0.98
base = np.vstack([uniq, hard_neg])
N_FAM = base.shape[0]
fam_topic = np.concatenate([topic, topic[hn_src]])
fam_dept = np.where(rng.random(N_FAM) < 0.8, topic_dept[fam_topic], rng.integers(0, N_DEPTS, N_FAM))
fam_fine = rng.integers(0, N_FINE, N_FAM)                         # uncorrelated with topic

n_exact = int(N_UNIQUE * EXACT_DUP_RATE)
n_near = int(N_UNIQUE * NEAR_DUP_RATE)
ex_src = rng.integers(0, N_UNIQUE, n_exact)
nr_src = rng.integers(0, N_UNIQUE, n_near)
near = normalise(uniq[nr_src] + noise(n_near, 0.1))               # same doc, cos ~0.995

X = np.vstack([base, base[ex_src], near])
X_fam = np.concatenate([np.arange(N_FAM), ex_src, nr_src])
X_dept, X_fine = fam_dept[X_fam], fam_fine[X_fam]
N_ALL = X.shape[0]

q_topic = rng.integers(0, N_TOPICS, N_QUERIES)
Q = normalise(centres[q_topic] + noise(N_QUERIES, 1.0))
Q_dept = topic_dept[q_topic]
Q_fine = rng.integers(0, N_FINE, N_QUERIES)

results["config"] = {
    "dim": DIM, "unique_documents": N_UNIQUE, "hard_negative_documents": N_HARD_NEG,
    "total_chunks_with_redundancy": int(N_ALL), "exact_dup_rate": EXACT_DUP_RATE,
    "near_dup_rate": NEAR_DUP_RATE, "broad_permission_groups": N_DEPTS,
    "narrow_permission_groups": N_FINE, "queries": N_QUERIES, "k": K,
    "threads_per_query": 1, "cores_for_builds": CORES, "engine": f"faiss {faiss.__version__}"}
print(json.dumps(results["config"], indent=2), flush=True)

# --------------------------------------------------- ingest-time dedup
t0 = time.perf_counter()
digests = np.array([hashlib.sha256(X[i].tobytes()).hexdigest() for i in range(N_ALL)])
_, first_idx, hash_id = np.unique(digests, return_index=True, return_inverse=True)
t_exact = time.perf_counter() - t0
surv = np.sort(first_idx)

t1 = time.perf_counter()
probe = hnsw(X[surv], m=16, ef_c=64, ef_s=64)
faiss.omp_set_num_threads(CORES)
D, I = probe.search(X[surv], 8)
faiss.omp_set_num_threads(1)
parent = np.arange(len(surv))


def find(a):
    while parent[a] != a:
        parent[a] = parent[parent[a]]
        a = parent[a]
    return a


for a in range(len(surv)):
    for d, b in zip(D[a, 1:], I[a, 1:]):
        if b >= 0 and d >= NEAR_DUP_SIM:
            ra, rb = find(a), find(int(b))
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
roots = np.array([find(a) for a in range(len(surv))])
canon = surv[np.unique(roots)]
t_near = time.perf_counter() - t1
del probe

Xc, Xc_dept, Xc_fine, Xc_fam = X[canon], X_dept[canon], X_fine[canon], X_fam[canon]
fams_kept = np.unique(Xc_fam)
lost_hard_neg = int(N_HARD_NEG - np.isin(np.arange(N_UNIQUE, N_FAM), fams_kept).sum())
lost_ordinary = int(N_UNIQUE - np.isin(np.arange(N_UNIQUE), fams_kept).sum())
residual = int(len(canon) - len(fams_kept))
results["dedup"] = {
    "chunks_before": int(N_ALL), "after_exact_hash": int(len(surv)),
    "after_near_dup_collapse": int(len(canon)),
    "reduction_pct": round(100 * (1 - len(canon) / N_ALL), 1),
    "near_dup_chunks_planted": n_near,
    "near_dup_recall_pct": round(100 * (1 - residual / n_near), 1),
    "residual_duplicates": residual,
    "hard_negatives_wrongly_merged": lost_hard_neg,
    "hard_negatives_total": N_HARD_NEG,
    "ordinary_documents_wrongly_merged": lost_ordinary,
    "exact_hash_seconds": round(t_exact, 2), "near_dup_seconds": round(t_near, 1)}
print(json.dumps(results["dedup"], indent=2), flush=True)

# ----------------------------------------- ground truth (broad permissions)
gt = {}
for d in range(N_DEPTS):
    ids = np.where(Xc_dept == d)[0]
    gt[d] = (ids, flat(Xc[ids]))
GT_FAMS = []
for i in range(N_QUERIES):
    ids, f = gt[int(Q_dept[i])]
    _, G = f.search(Q[i:i + 1], K)
    GT_FAMS.append(set(Xc_fam[ids[G[0]]].tolist()))


def evaluate(label, search_fn):
    for i in range(WARMUP):
        search_fn(i)
    lat, n_res, distinct, rec = [], [], [], []
    for i in range(N_QUERIES):
        t = time.perf_counter()
        fams = search_fn(i)
        lat.append(time.perf_counter() - t)
        n_res.append(len(fams))
        distinct.append(len(set(fams)))
        rec.append(len(set(fams) & GT_FAMS[i]) / K)
    row = {"label": label, "p50_ms": ms(lat, 50), "p95_ms": ms(lat, 95),
           "avg_results": round(float(np.mean(n_res)), 2),
           "distinct_documents_in_top10": round(float(np.mean(distinct)), 2),
           "document_recall_at_10": round(float(np.mean(rec)), 3)}
    print(json.dumps(row), flush=True)
    return row


def post_filter(index, vectors_fam, vectors_group, vectors_hash, fetch, group_of_query):
    def run(i):
        _, I = index.search(Q[i:i + 1], fetch)
        out, seen = [], set()
        for j in I[0]:
            if j < 0 or vectors_group[j] != group_of_query[i]:
                continue
            h = vectors_hash[j] if vectors_hash is not None else j
            if h in seen:
                continue
            seen.add(h)
            out.append(int(vectors_fam[j]))
            if len(out) == K:
                break
        return out
    return run


ablation = []
# A. exact scan, filter after, exact-hash dedup at query time
flat_all = flat(X)
ablation.append({**evaluate("A. Exact scan of every chunk, filter after",
                            post_filter(flat_all, X_fam, X_dept, hash_id, POST_FILTER_FETCH_EXACT, Q_dept)),
                 "index_mb": round(X.nbytes / 1e6, 1)})
# B. HNSW over every chunk
hnsw_all = hnsw(X)
ablation.append({**evaluate("B. + approximate index (HNSW)",
                            post_filter(hnsw_all, X_fam, X_dept, hash_id, POST_FILTER_FETCH_ANN, Q_dept)),
                 "index_mb": size_mb(hnsw_all)})
# C. dedup at ingest, HNSW, filter after
hnsw_c = hnsw(Xc)
ablation.append({**evaluate("C. + de-duplicate at ingest",
                            post_filter(hnsw_c, Xc_fam, Xc_dept, None, POST_FILTER_FETCH_ANN, Q_dept)),
                 "index_mb": size_mb(hnsw_c)})
# D/E. filter first: one index per permission group
parts, parts_sq = {}, {}
for d in range(N_DEPTS):
    ids = gt[d][0]
    parts[d] = (ids, hnsw(Xc[ids]))
    parts_sq[d] = (ids, hnsw(Xc[ids], sq=True))


def filter_first(p):
    def run(i):
        ids, idx = p[int(Q_dept[i])]
        _, I = idx.search(Q[i:i + 1], K)
        return [int(Xc_fam[ids[j]]) for j in I[0] if j >= 0]
    return run


ablation.append({**evaluate("D. + filter first (index per permission group)", filter_first(parts)),
                 "index_mb": round(sum(size_mb(v[1]) for v in parts.values()), 1)})
ablation.append({**evaluate("E. + int8 quantisation", filter_first(parts_sq)),
                 "index_mb": round(sum(size_mb(v[1]) for v in parts_sq.values()), 1)})
results["ablation_broad_permissions"] = ablation
del parts, parts_sq

# ------------------------------------ narrow permissions: post-filter starvation
narrow = []
canon_all_flat = flat(Xc)


def count_run(fn):
    for i in range(WARMUP):
        fn(i)
    lat, n = [], []
    for i in range(N_QUERIES):
        t = time.perf_counter()
        n.append(len(fn(i)))
        lat.append(time.perf_counter() - t)
    return {"p50_ms": ms(lat, 50), "avg_results": round(float(np.mean(n)), 2),
            "queries_with_fewer_than_10": int(sum(x < K for x in n))}


narrow.append({"label": "Exact scan, filter after (fetch 200)",
               **count_run(post_filter(canon_all_flat, Xc_fam, Xc_fine, None, POST_FILTER_FETCH_EXACT, Q_fine))})
narrow.append({"label": "HNSW, filter after (fetch 40)",
               **count_run(post_filter(hnsw_c, Xc_fam, Xc_fine, None, POST_FILTER_FETCH_ANN, Q_fine))})
fine_parts = {}
for g in range(N_FINE):
    ids = np.where(Xc_fine == g)[0]
    fine_parts[g] = (ids, hnsw(Xc[ids]))


def fine_first(i):
    ids, idx = fine_parts[int(Q_fine[i])]
    _, I = idx.search(Q[i:i + 1], K)
    return [int(Xc_fam[ids[j]]) for j in I[0] if j >= 0]


narrow.append({"label": "HNSW, filter first", **count_run(fine_first)})
results["narrow_permissions_1_of_64"] = narrow
for r in narrow:
    print(json.dumps(r), flush=True)
del hnsw_c, fine_parts, canon_all_flat

# ------------------------------------------- scaling: exact scan vs HNSW
scaling = []
for n in [25_000, 50_000, 100_000, 200_000, int(N_ALL)]:
    f = flat_all if n == N_ALL else flat(X[:n])
    h = hnsw_all if n == N_ALL else hnsw(X[:n])
    for i in range(WARMUP):
        f.search(Q[i:i + 1], K)
        h.search(Q[i:i + 1], K)
    lf, lh = [], []
    for i in range(200):
        t = time.perf_counter(); f.search(Q[i:i + 1], K); lf.append(time.perf_counter() - t)
        t = time.perf_counter(); h.search(Q[i:i + 1], K); lh.append(time.perf_counter() - t)
    scaling.append({"chunks": n, "exact_p50_ms": ms(lf, 50), "hnsw_p50_ms": ms(lh, 50)})
    print(json.dumps(scaling[-1]), flush=True)
results["scaling"] = scaling

# ------------------------------------- structured question: SQL vs top-k
N_INV = 2_000_000
inv = pd.DataFrame({
    "invoice_id": np.arange(N_INV),
    "vendor_id": np.char.add("V", np.char.zfill((np.arange(N_INV) % 1975).astype(str), 4)),
    "amount_eur": np.round(50 + rng.random(N_INV) * 20_000, 2),
    "status": np.where(rng.random(N_INV) < 0.06, "ON_HOLD", "OPEN")})
con = duckdb.connect()
con.execute("SET threads = 1")
con.register("inv_df", inv)
con.execute("CREATE TABLE invoice AS SELECT * FROM inv_df")
q = "SELECT sum(amount_eur), count(*) FROM invoice WHERE vendor_id = 'V0042' AND status = 'ON_HOLD'"
con.execute(q).fetchone()                      # warm-up
lat = []
for _ in range(20):
    t = time.perf_counter()
    total, n_match = con.execute(q).fetchone()
    lat.append(time.perf_counter() - t)
results["structured_question"] = {
    "question": "Total value of invoices on hold for vendor V0042?",
    "rows_in_table": N_INV, "matching_rows": int(n_match),
    "sql_answer_eur": round(float(total), 2), "sql_p50_ms": ms(lat, 50)}
print(json.dumps(results["structured_question"], indent=2), flush=True)

# ------------------------------------------------ illustrations (arithmetic)
results["illustrations"] = {
    "topk10_share_of_matching_rows_visible": round(K / int(n_match), 3),
    "resync_naive_reembed_chunks": int(N_ALL),
    "resync_hash_aware_reembed_chunks_if_2pct_unique_content_changes": int(N_FAM * 0.02),
    "resync_reduction_x": round(N_ALL / (N_FAM * 0.02), 1)}
print(json.dumps(results["illustrations"], indent=2), flush=True)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json"), "w") as fh:
    json.dump(results, fh, indent=2)
print("done", flush=True)
