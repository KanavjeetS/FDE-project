#!/usr/bin/env bash
# Create .env from .env.example if it is missing, and fill LOCAL_SECRET_KEYS with random values.
# Local development only. It never touches keys you must supply yourself (models, GitHub, AWS).
# Existing non-empty values are never overwritten. Run via `make env`.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
EXAMPLE="$ROOT/.env.example"
TARGET="$ROOT/.env"

if [ ! -f "$TARGET" ]; then
  cp "$EXAMPLE" "$TARGET"
  echo "created .env from .env.example"
fi

# Random local-only value: 32 alphanumeric characters.
random_value() {
  head -c 64 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | head -c 32
}

# Read the current value of KEY from .env (empty if unset).
current_value() {
  local key="$1"
  grep -E "^${key}=" "$TARGET" | tail -n1 | cut -d= -f2- || true
}

# Set KEY to VALUE in .env (in place, keeps the rest of the file).
set_value() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$TARGET" > "$tmp"
  cat "$tmp" > "$TARGET"
  rm -f "$tmp"
}

LOCAL_KEYS="$(grep -E '^LOCAL_SECRET_KEYS=' "$EXAMPLE" | cut -d= -f2-)"
for key in $LOCAL_KEYS; do
  if [ -z "$(current_value "$key")" ]; then
    set_value "$key" "$(random_value)"
    echo "filled $key (local random value)"
  fi
done

# The OpenFGA store id is created by `make foundry-init`. Until then, a placeholder keeps
# `docker compose config` valid; the api-gateway will refuse to start with it, by design.
if [ -z "$(current_value OPENFGA_STORE_ID)" ]; then
  set_value OPENFGA_STORE_ID "pending-foundry-init"
  echo "set OPENFGA_STORE_ID placeholder (run make foundry-init)"
fi

echo ".env ready (user-supplied keys left blank until you provide them)"
