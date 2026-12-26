#!/usr/bin/env bash
# Core/ERP are already healthy; run ONLY on a fresh hosted runner. Never accepts a target URL.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ "$PWD" == "${GITHUB_WORKSPACE:?}" && -f data/raw/manifest.jsonl ]]
grep -Fxq 'PG_HOST=localhost' .env
grep -Fxq 'PG_DB=controltower' .env
export PG_HOST=127.0.0.1 PG_PORT=5432 PG_DB=controltower
export AWS_EC2_METADATA_DISABLED=true KL_LLM=off CT_EVAL_BUDGET_USD=0

# Keep a fresh migrated database for tests requiring a prebuilt population. The other database
# MUST stay empty until its isolated ontology-building assertions run (they skip if preseeded).
# Both databases live in the one job-local container and disappear with its volume.
docker compose --env-file .env -f infra/docker-compose.yml --profile core exec -T postgres \
  sh -ec 'test "$POSTGRES_DB" = controltower; createdb -U "$POSTGRES_USER" -T "$POSTGRES_DB" ct_ci_fixture'

# Every module deferred from this pass is explicitly run below, not suppressed.
seeded=(tests/smoke/test_sample_live.py tests/smoke/test_synth_live.py tests/smoke/test_dq_bpi_live.py)
selection=()
for module in "${seeded[@]}"; do selection+=(--ignore "$module"); done
uv run --locked pytest -q tests/smoke -k 'not openfoundry' "${selection[@]}"

export PG_DB=ct_ci_fixture CT_SMOKE_CORPUS=ci-synthetic-v1
for module in land stage_xes stage_ocel sim_p2p; do
  uv run --locked python -m "ct_loader.$module"
done
uv run --locked python -m ct_loader.dq_bpi --table bpi_event
uv run --locked python -m ct_loader.build_ont.run
uv run --locked python -m ct_loader.synth.run
uv run --locked pytest -q "${seeded[@]}"
