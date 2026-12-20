#!/usr/bin/env bash
# Staging smoke (G9.5): on every host, the deployed sha equals HEAD, containers are running and none
# is unhealthy. Read-only; prints no secrets.
# usage: infra/deploy/smoke.sh [staging] [--dry-run]
# Env:   CT_INSTANCE_IDS (else terraform output), CT_REGION, CT_DEPLOY_SHA (default: git HEAD)
set -euo pipefail
# shellcheck source=infra/deploy/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
parse_common_args "$@"
[ "${#REST_ARGS[@]}" -eq 0 ] || die "unknown argument: ${REST_ARGS[0]}"

SHA="${CT_DEPLOY_SHA:-$(git -C "$(repo_root)" rev-parse HEAD)}"
INSTANCES="$(resolve_instances)"
echo "smoke: env=$DEPLOY_ENV expected sha=${SHA:0:12}"

FAILED=0
for instance in $INSTANCES; do
  echo "smoke: checking $instance"
  ssm_run "$instance" "ct smoke ${SHA:0:12}" \
    "set -euo pipefail" \
    "test \"\$(cat /opt/ct/DEPLOYED_SHA)\" = $SHA" \
    "test \"\$(docker ps -q | wc -l)\" -gt 0" \
    "test \"\$(docker ps -q --filter health=unhealthy | wc -l)\" -eq 0" \
    "docker ps --format '{{.Names}} {{.Status}}'" || FAILED=1
done
[ "$FAILED" = 0 ] || die "smoke failed on at least one host"
echo "smoke: ok"
