#!/usr/bin/env bash
# Create an ERPNext v16 site with erpnext and ct_hooks (task 3.18, spec section 7.1).
# Usage: infra/scripts/new_site.sh SITE      (SITE matches ^[a-z0-9-]+\.localhost$)
#        CT_SITE_SUFFIX replaces localhost (SITE = <name>.$CT_SITE_SUFFIX; unset or empty = localhost).
#        CT_NEW_SITE_DRY_RUN=1 stops after the name check and prints the derived SLUG (tests only).
# An existing site exits 0 and changes nothing. The admin password is generated here, written to
# .env as ERPNEXT_<SLUG>_ADMIN_PASSWORD through env_set.py (never printed), and reaches the backend
# container through `docker compose exec -e`, so no secret appears on a command line.
# Needs the erp profile up (make up-erp). Requires the backend container to be running.
set -euo pipefail
umask 077

SITE="${1:-}"
SUFFIX="${CT_SITE_SUFFIX:-localhost}"
if ! [[ "$SUFFIX" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$ ]]; then
  echo "new_site: CT_SITE_SUFFIX must be a plain lower-case domain name" >&2
  exit 2
fi
SUFFIX_RE="${SUFFIX//./\\.}"
if ! [[ "$SITE" =~ ^[a-z0-9-]+\.${SUFFIX_RE}$ ]]; then
  echo "new_site: SITE must match ^[a-z0-9-]+\\.${SUFFIX_RE}\$" >&2
  exit 2
fi
SLUG="$(printf '%s' "${SITE%."$SUFFIX"}" | tr 'a-z-' 'A-Z_')"
if [ "${CT_NEW_SITE_DRY_RUN:-}" = "1" ]; then
  echo "new_site: dry run SLUG=$SLUG"
  exit 0
fi

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="$ROOT/.env"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f "$ROOT/infra/docker-compose.yml" --profile core --profile erp)

# One value from .env, read without echoing it.
env_value() {
  grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true
}

MARIADB_ROOT_PASSWORD="$(env_value ERPNEXT_DB_ROOT_PASSWORD)"
if [ -z "$MARIADB_ROOT_PASSWORD" ]; then
  echo "new_site: ERPNEXT_DB_ROOT_PASSWORD is empty in .env (run make env)" >&2
  exit 2
fi
export MARIADB_ROOT_PASSWORD

if "${COMPOSE[@]}" exec -T backend test -d "sites/$SITE" >/dev/null 2>&1; then
  echo "new_site: $SITE exists"
  exit 0
fi

# tr is stopped by SIGPIPE once head has its 32 bytes; that is expected, hence `|| true`.
PW="$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32 || true)"
export PW
printf '{"ERPNEXT_%s_ADMIN_PASSWORD":"%s"}' "$SLUG" "$PW" \
  | python3 "$ROOT/infra/scripts/env_set.py" >/dev/null
echo "new_site: admin password for $SITE written to .env"

export SITE
"${COMPOSE[@]}" exec -T -e SITE -e MARIADB_ROOT_PASSWORD -e PW backend bash -c '
  bench new-site "$SITE" \
    --mariadb-user-host-login-scope="%" \
    --db-root-username root \
    --db-root-password "$MARIADB_ROOT_PASSWORD" \
    --admin-password "$PW" \
    --install-app erpnext \
    --install-app ct_hooks
'
echo "new_site: created $SITE"
