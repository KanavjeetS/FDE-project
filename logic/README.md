# logic

The logic layer (Phase 4): SQL features, GoRules Zen decision tables, the exception writer, supplier
risk, declare checks and the lead-time model. Package: `ct_logic`. The pm4py lab is a separate member
in `logic/conformance` (see its README).

## Commands

Run from the repository root. Each is a `make` target; the Python equivalent is shown.

| Make | What it does |
| --- | --- |
| `make logic` | One run at the clock, export to `data/work/logic/exceptions-<as_of>.jsonl` (`python -m ct_logic.run --as-of clock --export auto`) |
| `make logic-clock CMD="set end"` | Show, set, advance, freeze or step the clock (`python -m ct_logic.clock`) |
| `make logic-replay FROM=2018-02-15T00:00:00Z TO=end STEP=30d` | One run per tick (`python -m ct_logic.replay`) |
| `make logic-report` | `data/work/logic/report-<as_of>.json`: fires per 1,000 items, inbox per analyst, conformance |
| `make leadtime` | Lead-time model: trains, ships only if it beats the supplier-median baseline |
| `make conformance-lab FLOW=THREE_WAY_INV_AFTER_GR` | pm4py token replay and alignments for one flow (lab only) |
| `make logic-scratch` | Build the scratch database template for the live tests (`CT_LOGIC_SCRATCH=1 make test-py`) |
| `make gate4` | The Gate 4 sequence on the dev database (after Gate 3 planting) |

`run` options: `--as-of clock|cutover|end|<ISO>` (default `clock`), `--engine zen|reference`,
`--rules R1,R3` (default all nine), `--no-risk`, `--no-declare`, `--export PATH|auto`,
`--resolve-entities true|false`. Exit codes: 0 ok, 1 failure, 2 usage, 4 another run holds the
advisory lock (`pg_try_advisory_lock(hashtext('ct_logic'))`).

A run records one `ops.logic_run` row (`running`, then `ok` or `failed`). A failed run rolls back its
open stage and is recorded as `failed`; the lock is released in every case.

## The replay clock

One row, `ops.clock`, holds the time the logic runs at. A run recomputes everything at its time, with
no incremental state, so a result depends only on the data, the clock, the rule versions and the
settings. `end` is `9999-12-31T23:59:59Z`. A run with `--as-of clock` (and the replay) leaves the clock
at the time it ran. Going back in time is allowed: an engine-resolved exception reopens (REOPENED).

## The engine and its twin

Each rule is one JDM file in `rules/<rule>.json` (one decision table, hit policy `first`). The manifest
(`rules/manifest.json`) gives each file its version and SHA-256; a file that changes without a manifest
update fails the tests. `ct_logic.engine.ZenEngine` evaluates the tables with `zen-engine`;
`ct_logic.reference.ReferenceEngine` is a Python twin of the same nine tables. Every case in
`rules/tests/*.cases.json` and 500 random inputs per rule must give the same decision from both
(`logic/tests/test_engine_parity.py`). A full run with `--engine reference` must write the same export
bytes as one with the Zen tables.

## The AGPL note

Nothing in `ct_logic` imports pm4py. The conformance lab (`logic/conformance`, AGPL-3.0) is kept in
its own member so the rest of the workspace is not affected. Its results are teaching material, not
controls (PHASE_4_PLAN L28).

## Tests

- `make test-py` runs the unit tests (no database). The live tests in `tests/smoke/logic` are skipped
  unless `CT_LOGIC_SCRATCH=1` and the template exists (`make logic-scratch`). They never touch the dev
  database: each test works on a copy of `ct_logic_scratch_tpl`.
- The scratch fixture is `logic/tests/fixtures/ont_logic.sql`, with the expected set in
  `logic/tests/fixtures/EXPECTED.md` (PHASE_4_PLAN section 8).
