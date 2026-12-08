#!/usr/bin/env bash
# Set the password of the application login role ct_app (migration 0005; ADR-15) from
# PG_APP_PASSWORD in .env. Run by `make db-migrate` after the migrations; safe to run again.
#
# The value is never printed and never put on a command line: it travels only in the environment
# of `docker compose exec`, and psql reads it with \getenv, so it does not show in `ps` output.
# The session turns statement logging off first, so even a failed ALTER ROLE is not written to the
# server log with the password in it.
# `make env` fills PG_APP_PASSWORD with a random local-only value when it is empty.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TARGET="$ROOT/.env"

# The last KEY= line, read the way ct_dataplane.db.read_env_file reads it, so the role gets the
# same password the app sends: a trailing " # ..." is dropped, then spaces, tabs and a CR (a CRLF
# file) at either end. A value that starts with '#' is a leaked comment and counts as empty.
env_value() {
  local key="$1" value
  value="$(grep -E "^${key}=" "$TARGET" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
  value="${value%% #*}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  case "$value" in
    '#'*) value="" ;;
  esac
  printf '%s' "$value"
}

user="$(env_value PG_APP_USER)"
if [ "${user:-ct_app}" != "ct_app" ]; then
  echo "db_app_role: PG_APP_USER must be ct_app (the role migration 0005 creates)" >&2
  exit 1
fi

password="$(env_value PG_APP_PASSWORD)"
if [ -z "$password" ]; then
  echo "db_app_role: PG_APP_PASSWORD is empty in .env. Run: make env && make db-migrate" >&2
  echo "db_app_role: until then ct_app cannot log in, and make ingest-demo stops." >&2
  exit 1
fi

PG_APP_PASSWORD="$password" env -u OPENFGA_STORE_ID \
  docker compose --env-file "$TARGET" -f "$ROOT/infra/docker-compose.yml" --profile core \
  exec -T -e PG_APP_PASSWORD postgres \
  sh -c 'psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
\getenv app_password PG_APP_PASSWORD
SET log_statement = 'none';
SET log_min_error_statement = panic;
ALTER ROLE ct_app WITH LOGIN PASSWORD :'app_password';
SQL
echo "db_app_role: ct_app password set from .env"
