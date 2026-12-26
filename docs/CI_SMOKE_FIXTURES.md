# Public synthetic core + ERP smoke run

The integration workflow runs on an ephemeral GitHub-hosted runner, on pull requests, pushes to
main, or manual dispatch. It uses no GitHub environment, model key, trainer repository or cloud
deployment. The staging workflow remains manual. The masked local credentials are generated for the
job, not read from deployment settings. Compose services and their volumes are removed on exit.

There are two databases. The initial migrated database exercises the existing clean-slate tests,
including ontology rebuild and idempotence. A copy of the pristine migrations is populated through
the real land, stage, data-quality, build and synth entry points. The three modules requiring this
data run explicitly against that copy. The sampler must draw 1,500 orders from 1,536 generated
orders, including three forced IDs, and compare expected receipts with live SQL. No sample output,
answer key or trainer data is copied in.

The inputs are publicly defined synthetic transactions, not customer data or the published full
datasets whose paths the loader requires. The manifest identifies the fixture and its SHA-256 is
printed at setup. The checked-in 24-event simulated log has a hand-checked reuse vector: one reused
invoice and one reused PO, zero reused receipts/payments. Its exact digest is checked before using
those assertions. Default full-source behavior still expects 41/40/41/30. This workflow does not
claim the full published-data, foundry, staging, field accuracy or production load gates passed.

For an offline file-only check, run
`uv run --locked pytest -q tests/infra/test_ci_smoke_fixtures.py`. To generate a local copy, use
`python infra/scripts/ci_smoke_fixtures.py --data /path/to/new/folder`; the generator refuses
existing raw/work trees and never connects to a database.
