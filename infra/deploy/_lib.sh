#!/usr/bin/env bash
# Shared helpers for infra/deploy/*.sh (task 9.8, ADR-24 D5). Source it; do not run it.
# Every script supports --dry-run: AWS commands are printed (never run) with secret values redacted.
# shellcheck shell=bash

CT_REGION="${CT_REGION:-ap-south-1}"
DRY_RUN=0
DEPLOY_ENV="staging"

die() {
  echo "error: $*" >&2
  exit 2
}

# Print a command in dry-run mode, otherwise run it. Arguments are shell-quoted when printed.
run() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN:'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

# Parse the arguments every script shares. Unknown arguments are left in REST_ARGS.
parse_common_args() {
  REST_ARGS=()
  local arg
  for arg in "$@"; do
    case "$arg" in
      --dry-run) DRY_RUN=1 ;;
      staging) DEPLOY_ENV="staging" ;;
      prod | production) die "prod is not built (ADR-24 section 6); only staging exists" ;;
      *) REST_ARGS+=("$arg") ;;
    esac
  done
  # shellcheck disable=SC2034  # used by the scripts that source this file
  SSM_PATH="/ct/${DEPLOY_ENV}"
  export CT_REGION
}

repo_root() {
  cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd
}

# Artifacts bucket: CT_ARTIFACTS_BUCKET, else `terraform output` (local state, no AWS call).
resolve_bucket() {
  if [ -n "${CT_ARTIFACTS_BUCKET:-}" ]; then
    printf '%s' "$CT_ARTIFACTS_BUCKET"
    return
  fi
  local out
  if out="$(terraform -chdir="$(repo_root)/infra/terraform" output -raw artifacts_bucket 2> /dev/null)" && [ -n "$out" ]; then
    printf '%s' "$out"
    return
  fi
  [ "$DRY_RUN" = 1 ] && {
    printf '%s' "<artifacts-bucket>"
    return
  }
  die "set CT_ARTIFACTS_BUCKET (or run terraform apply so 'terraform output artifacts_bucket' works)"
}

# Instance ids, space separated: CT_INSTANCE_IDS, else `terraform output -json instance_ids`.
resolve_instances() {
  if [ -n "${CT_INSTANCE_IDS:-}" ]; then
    printf '%s' "$CT_INSTANCE_IDS"
    return
  fi
  local out
  if out="$(terraform -chdir="$(repo_root)/infra/terraform" output -json instance_ids 2> /dev/null)" && [ -n "$out" ]; then
    python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin).values()))' <<< "$out"
    return
  fi
  [ "$DRY_RUN" = 1 ] && {
    printf '%s' "<instance-id>"
    return
  }
  die "set CT_INSTANCE_IDS (or run terraform apply so 'terraform output instance_ids' works)"
}

# Run a list of shell commands on one instance with SSM Run Command and wait for the result.
# usage: ssm_run <instance-id> <comment> <command>...
ssm_run() {
  local instance="$1" comment="$2"
  shift 2
  local params
  params="$(python3 -c 'import json,sys; print(json.dumps({"commands": sys.argv[1:]}))' "$@")"
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN: aws ssm send-command --region %s --instance-ids %s --document-name AWS-RunShellScript --comment %q --parameters %q --query Command.CommandId --output text\n' \
      "$CT_REGION" "$instance" "$comment" "$params"
    printf 'DRY-RUN: aws ssm wait command-executed --region %s --command-id <command-id> --instance-id %s\n' "$CT_REGION" "$instance"
    printf 'DRY-RUN: aws ssm get-command-invocation --region %s --command-id <command-id> --instance-id %s --query StandardOutputContent --output text\n' \
      "$CT_REGION" "$instance"
    return 0
  fi
  local cid
  cid="$(aws ssm send-command --region "$CT_REGION" --instance-ids "$instance" \
    --document-name AWS-RunShellScript --comment "$comment" --parameters "$params" \
    --query Command.CommandId --output text)"
  local rc=0
  aws ssm wait command-executed --region "$CT_REGION" --command-id "$cid" --instance-id "$instance" || rc=$?
  aws ssm get-command-invocation --region "$CT_REGION" --command-id "$cid" --instance-id "$instance" \
    --query '[Status,StandardOutputContent,StandardErrorContent]' --output text || true
  return "$rc"
}
