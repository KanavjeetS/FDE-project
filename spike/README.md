# Spike evidence (design phase, 30 Nov – 1 Dec 2026)

- `p2p-pack/`: minimal open-foundry domain pack (Supplier, Invoice, HoldInvoice, ReleaseInvoice). Grow it into `packs/p2p` in Phase 2.
- `mock_erpnext.py` was moved to `tests/mocks/mock_erpnext.py` (Phase 0): it records every request it receives; `--fail` returns HTTP 500 to test rollback.
- `kl_bench/`: knowledge-layer ablation benchmark and its results (FAISS, synthetic, seed 7). Starting point for Phase 8.
Results are summarised in docs/OPEN_FOUNDRY.md and docs/DESIGN.md §11.
