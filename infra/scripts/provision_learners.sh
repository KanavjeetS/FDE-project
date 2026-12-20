#!/usr/bin/env bash
# Provision learner sites learner1..learnerN from the golden snapshot (PHASE_9_PLAN D8, G9.7/G9.8).
# Usage: infra/scripts/provision_learners.sh N
#   N is an integer from 1 to 999. Each site goes through reset_learner.sh golden (create if missing,
#   restore, rotate), so its API key lands in .env as ERPNEXT_LEARNER<i>_API_KEY / _API_SECRET.
#   CT_SITE_SUFFIX selects the domain (unset = localhost), as in reset_learner.sh.
# Sequential on purpose: every reset writes .env through env_set.py, and parallel writers can lose
# each other's updates. Parallel provisioning needs a lock around that write first (not done here).
# Stops at the first failed reset. Prints site names and elapsed seconds only; no secret is printed.
set -euo pipefail
umask 077
START="$(date +%s)"

if [ "$#" -ne 1 ]; then
  echo "usage: provision_learners.sh N" >&2
  exit 2
fi
N="$1"
if ! [[ "$N" =~ ^[1-9][0-9]{0,2}$ ]]; then
  echo "provision_learners: N must be an integer from 1 to 999" >&2
  exit 2
fi
SUFFIX="${CT_SITE_SUFFIX:-localhost}"
if ! [[ "$SUFFIX" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$ ]]; then
  echo "provision_learners: CT_SITE_SUFFIX must be a plain lower-case domain name" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# CT_PROVISION_RESET_SCRIPT is for the tests only (a stub); normal runs use reset_learner.sh.
RESET="${CT_PROVISION_RESET_SCRIPT:-$ROOT/infra/scripts/reset_learner.sh}"

for i in $(seq 1 "$N"); do
  site="learner${i}.${SUFFIX}"
  if ! CT_SITE_SUFFIX="$SUFFIX" bash "$RESET" "$site" golden; then
    echo "provision_learners: $site failed; stopped after $((i - 1)) of $N" >&2
    exit 1
  fi
  echo "provision_learners: $site ready"
done
echo "provision_learners: $N sites from golden in $(( $(date +%s) - START )) s"
