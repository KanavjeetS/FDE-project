"""The bridge: ont (Postgres) to open-foundry (Phase 2, tasks 2.11, 2.12 and 2.17).

ont_hash: the content hash the fixture writes and the bridge recomputes.
fixture:  the seeded generator of the 10,000-row fixture (Phase 2, task 2.11).
provenance: the generated provenance.yaml of the pack (Phase 2, task 2.12).
mapping:  ont rows to upsertObject and upsertLink operations (pure; spec 2.4).
batcher:  groups operations into bulk batches of at most 1,000 (pure; spec 2.5).
client:   token, bulk POST and the retry table (stdlib urllib; spec 2.5).
fga:      the org relation tuples in OpenFGA (spec 2.6).
reader:   ont read as ct_bridge in one snapshot, keyset pages (spec 2.3).
reconcile: ont against open-foundry, row by row and link by link, read as ct_reconcile (spec 2.9).
run:      the CLI: sync, org tuples, reconciliation, exit codes (spec 2.7, 2.10).
"""
