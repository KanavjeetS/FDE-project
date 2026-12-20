#!/usr/bin/env bash
# Write SSM SecureString parameters under /ct/<env>/ from environment variables of the same NAME.
# Values are read from the environment by name, sent to the AWS CLI on stdin as JSON (never on a
# command line), and never printed. Refuses unset or empty values.
# usage: set -a; . ./.env; set +a; infra/deploy/push_secrets.sh [staging] [--dry-run] [--only NAME]...
# The names mirror variable "secret_names" in infra/terraform/variables.tf (a test keeps them in step).
set -euo pipefail
# shellcheck source=infra/deploy/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
parse_common_args "$@"

SECRET_NAMES=(
  PG_PASSWORD
  PG_APP_PASSWORD
  ERPNEXT_ADMIN_PASSWORD
  ERPNEXT_DB_ROOT_PASSWORD
  ERPNEXT_SERVICE_API_KEY
  ERPNEXT_SERVICE_API_SECRET
  KEYCLOAK_ADMIN_PASSWORD
  OF_OIDC_CLIENT_SECRET
  CT_BRIDGE_CLIENT_SECRET
  ACTIONS_TOKEN
  ANTHROPIC_API_KEY
)

SELECTED=()
i=0
while [ "$i" -lt "${#REST_ARGS[@]}" ]; do
  case "${REST_ARGS[$i]}" in
    --only)
      i=$((i + 1))
      [ "$i" -lt "${#REST_ARGS[@]}" ] || die "--only needs a NAME"
      SELECTED+=("${REST_ARGS[$i]}")
      ;;
    *) die "unknown argument: ${REST_ARGS[$i]}" ;;
  esac
  i=$((i + 1))
done
if [ "${#SELECTED[@]}" -eq 0 ]; then
  SELECTED=("${SECRET_NAMES[@]}")
else
  for n in "${SELECTED[@]}"; do
    grep -qx "$n" <<< "$(printf '%s\n' "${SECRET_NAMES[@]}")" || die "$n is not a managed secret name"
  done
fi

# Refuse before writing anything if any value is unset or empty (names only in the message).
MISSING=()
for n in "${SELECTED[@]}"; do
  [ -n "${!n:-}" ] || MISSING+=("$n")
done
if [ "${#MISSING[@]}" -gt 0 ]; then
  echo "error: refusing to push: empty or unset in the environment: ${MISSING[*]}" >&2
  exit 2
fi

echo "push_secrets: env=$DEPLOY_ENV path=$SSM_PATH region=$CT_REGION count=${#SELECTED[@]}"
for n in "${SELECTED[@]}"; do
  if [ "$DRY_RUN" = 1 ]; then
    echo "DRY-RUN: aws ssm put-parameter --region $CT_REGION --cli-input-json file:///dev/stdin   # Name=$SSM_PATH/$n Type=SecureString Overwrite=true Value=<redacted>"
  else
    SECRET_NAME="$n" SSM_NAME="$SSM_PATH/$n" python3 -c '
import json, os
print(json.dumps({"Name": os.environ["SSM_NAME"], "Type": "SecureString",
                  "Overwrite": True, "Value": os.environ[os.environ["SECRET_NAME"]]}))
' | aws ssm put-parameter --region "$CT_REGION" --cli-input-json file:///dev/stdin > /dev/null
    echo "push_secrets: wrote $SSM_PATH/$n"
  fi
done
