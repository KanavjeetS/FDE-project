#!/usr/bin/env bash
# Create the OpenFGA store that open-foundry (production mode) needs, and write its id to .env.
# Run after `make up` (the foundry profile). Idempotent: an existing real store id is kept.
# Local development only. Run via `make foundry-init`.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TARGET="$ROOT/.env"
[ -f "$TARGET" ] || { echo ".env missing: run make env first" >&2; exit 1; }

# A value that starts with '#' is a comment that leaked into the value, so it counts as unset.
current_value() {
  local value
  value="$(grep -E "^$1=" "$TARGET" | tail -n1 | cut -d= -f2- || true)"
  value="${value#"${value%%[![:space:]]*}"}"
  case "$value" in
    '#'*) value="" ;;
  esac
  printf '%s' "$value"
}

set_value() {
  local key="$1" value="$2" tmp
  if ! grep -qE "^${key}=" "$TARGET"; then
    printf '%s=%s\n' "$key" "$value" >> "$TARGET"
    return
  fi
  tmp="$(mktemp)"
  awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$TARGET" > "$tmp"
  cat "$tmp" > "$TARGET"
  rm -f "$tmp"
}

OPENFGA_URL="$(current_value OPENFGA_URL)"
OPENFGA_URL="${OPENFGA_URL:-http://localhost:8280}"

existing="$(current_value OPENFGA_STORE_ID)"
if [ -n "$existing" ] && [ "$existing" != "pending-foundry-init" ]; then
  echo "OPENFGA_STORE_ID already set ($existing); keeping it"
  exit 0
fi

echo "waiting for OpenFGA at $OPENFGA_URL"
for _ in $(seq 1 60); do
  if curl -fsS "$OPENFGA_URL/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS "$OPENFGA_URL/healthz" >/dev/null

response="$(curl -fsS -X POST "$OPENFGA_URL/stores" -H 'content-type: application/json' -d '{"name":"openfoundry"}')"
store_id="$(printf '%s' "$response" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
set_value OPENFGA_STORE_ID "$store_id"
echo "OPENFGA_STORE_ID written to .env"
