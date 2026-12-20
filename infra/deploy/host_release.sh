#!/usr/bin/env bash
# Runs ON the host (via SSM Run Command, started by deploy.sh) from the unpacked release.
# usage: host_release.sh <sha> [--dry-run]
# Reads /opt/ct/{COMPOSE_PROFILES,SSM_PATH,REGION,HOST_ROLE} written by the first-boot user data.
# Secrets: fetched from SSM into /opt/ct/.env (root, mode 600); values are never printed.
set -euo pipefail
set +x

DRY_RUN=0
SHA=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *) SHA="$arg" ;;
  esac
done
[ -n "$SHA" ] || {
  echo "usage: host_release.sh <sha> [--dry-run]" >&2
  exit 2
}

CT_HOME="${CT_HOME:-/opt/ct}"
REL="$CT_HOME/releases/$SHA"

run() {
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN:'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

if [ "$DRY_RUN" = 1 ]; then
  PROFILES="${CT_PROFILES:-core,erp,app}"
  SSM_PATH="${CT_SSM_PATH:-/ct/staging}"
  REGION="${CT_REGION:-ap-south-1}"
else
  PROFILES="$(cat "$CT_HOME/COMPOSE_PROFILES")"
  SSM_PATH="$(cat "$CT_HOME/SSM_PATH")"
  REGION="$(cat "$CT_HOME/REGION")"
  [ -d "$REL" ] || {
    echo "host_release: $REL missing" >&2
    exit 2
  }
fi

# Switch the current symlink atomically.
run ln -sfn "$REL" "$CT_HOME/current.new"
run mv -T "$CT_HOME/current.new" "$CT_HOME/current"

# Secrets from SSM Parameter Store into the env file; refuse placeholders (push_secrets.sh not run yet).
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: aws ssm get-parameters-by-path --region $REGION --path $SSM_PATH --with-decryption > $CT_HOME/.env (values redacted, mode 600)"
else
  umask 077
  tmp="$CT_HOME/.env.new"
  : > "$tmp"
  aws ssm get-parameters-by-path --region "$REGION" --path "$SSM_PATH" --with-decryption \
    --query 'Parameters[].[Name,Value]' --output text |
    while IFS=$'\t' read -r name value; do
      if [ "$value" = "set-by-push-secrets" ] || [ -z "$value" ]; then
        echo "host_release: ${name##*/} is still a placeholder; run infra/deploy/push_secrets.sh" >&2
        exit 3
      fi
      printf '%s=%s\n' "${name##*/}" "$value" >> "$tmp"
    done
  chmod 600 "$tmp"
  mv "$tmp" "$CT_HOME/.env"
fi

COMPOSE=(docker compose --env-file "$CT_HOME/.env" -f "$CT_HOME/current/infra/docker-compose.yml")
PROFILE_ARGS=()
IFS=',' read -r -a PLIST <<< "$PROFILES"
for p in "${PLIST[@]}"; do
  PROFILE_ARGS+=(--profile "$p")
done

# ERPNext image is built on the ERPNext host only.
case ",$PROFILES," in
  *,erp,*) run bash "$CT_HOME/current/erpnext/build.sh" ;;
esac

run "${COMPOSE[@]}" "${PROFILE_ARGS[@]}" up -d --wait

if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: echo $SHA > $CT_HOME/DEPLOYED_SHA"
else
  echo "$SHA" > "$CT_HOME/DEPLOYED_SHA"
fi
echo "host_release: ${SHA:0:12} live (profiles: $PROFILES)"
