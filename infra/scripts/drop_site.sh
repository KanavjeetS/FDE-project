#!/usr/bin/env bash
# Drop an ERPNext v16 site (task 3.18, spec section 7.1).
# Usage: infra/scripts/drop_site.sh SITE      (SITE matches ^[a-z0-9-]+\.localhost$)
# golden.localhost is refused unless CONFIRM=yes. A missing site exits 0. The root password is
# passed with `docker compose exec -e`, never as an argument.
set -euo pipefail
umask 077

SITE="${1:-}"
if ! [[ "$SITE" =~ ^[a-z0-9-]+\.localhost$ ]]; then
  echo "drop_site: SITE must match ^[a-z0-9-]+\\.localhost\$" >&2
  exit 2
fi
if [ "$SITE" = "golden.localhost" ] && [ "${CONFIRM:-}" != "yes" ]; then
  echo "drop_site: refusing golden.localhost without CONFIRM=yes" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="$ROOT/.env"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f "$ROOT/infra/docker-compose.yml" --profile core --profile erp)

MARIADB_ROOT_PASSWORD="$(grep -E '^ERPNEXT_DB_ROOT_PASSWORD=' "$ENV_FILE" | tail -n1 | cut -d= -f2- || true)"
if [ -z "$MARIADB_ROOT_PASSWORD" ]; then
  echo "drop_site: ERPNEXT_DB_ROOT_PASSWORD is empty in .env (run make env)" >&2
  exit 2
fi
export MARIADB_ROOT_PASSWORD

if ! "${COMPOSE[@]}" exec -T backend test -d "sites/$SITE" >/dev/null 2>&1; then
  echo "drop_site: $SITE does not exist"
  exit 0
fi

export SITE
"${COMPOSE[@]}" exec -T -e SITE -e MARIADB_ROOT_PASSWORD backend bash -c '
  bench drop-site "$SITE" --force --no-backup --db-root-password "$MARIADB_ROOT_PASSWORD"
'
echo "drop_site: dropped $SITE"
