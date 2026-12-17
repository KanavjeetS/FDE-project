# loader

Python loader for the BPI Challenge 2019 data and the simulated P2P log: land, stage, build the
ontology, add the synthetic layer, draw the ERPNext sample and project it into ERPNext. Package:
`ct_loader`. Built in Phase 1 and Phase 3 (specs: `docs/phases/PHASE_3_SPEC_LOADER.md`,
`docs/phases/PHASE_3_SPEC_PROJECTION.md`).

## Pipeline

Run from the repository root. `make seed` runs land through sample in order; `make bridge` and
`make project` follow. Every step writes one `ops.load_run` row and a re-run with the same input
reports 0 inserted and 0 updated.

| Step | Make target | Module | Writes |
| --- | --- | --- | --- |
| Land raw files | `make land` | `ct_loader.land` | `raw.*` with SHA-256 per file |
| Stage the logs | `make stage` | `ct_loader.stage_xes`, `ct_loader.stage_ocel`, `ct_loader.dq_bpi` | `stg.bpi_event`, OCEL tables, DQ rows |
| Simulated log | `make sim` | `ct_loader.sim_p2p` | `stg.sim_event` and its DQ rows |
| Ontology | `make build-ont` | `ct_loader.build_ont.run` | `ont.*` with provenance columns |
| Synthetic layer | `make synth` | `ct_loader.synth.run` | prices, terms, authority, LEIs, email (`CT_SYNTH_SEED`) |
| Plant cases | `make plant` | `ct_trainer.run` (private `trainer/`) | planted values in `ont`, answer key in `trainer/` |
| Sample | `make sample` | `ct_loader.sample` | `data/work/sample.jsonl` (`CT_SAMPLE_SEED`) |
| Project | `make project` | `ct_loader.project` + `ct_hooks.projection.*` | site `golden.localhost`, `ont.external_id` |
| Snapshot | `make snapshot KIND=` | `infra/scripts/snapshot.sh` | `data/work/backups/` and `manifest.jsonl` |
| Learner site | `make reset-learner SITE=` | `infra/scripts/reset_learner.sh` | restored site, rotated keys in `.env` |

`build-ont` and `synth` rewrite the values the planter changed, so run `plant` again after either.

## Rules

- Raw data is never changed: dirty values stay in `ont` with a quality flag (`ts_quality`, DQ rows).
- Every `ont` row carries `_src_system`, `_src_record_id`, `_load_id` and `_loaded_at`.
- `synth`, `project`, `snapshot` and `reset-learner` stop when the data disk has less than 15 GB free.
- Secrets come from `.env` only and never appear on a command line, in a log or in an error message.

## Tests

`uv run pytest loader/tests` (unit, coverage ≥ 85%); live checks are under `tests/smoke/` and the
Gate 3 suite under `tests/gate3/` (`make gate3`).
