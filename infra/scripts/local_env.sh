#!/usr/bin/env bash
# Create .env from .env.example if it is missing, and fill LOCAL_SECRET_KEYS with random values.
# Local development only. It never touches keys you must supply yourself (models, GitHub, AWS).
# Existing non-empty values are never overwritten. Run via `make env`.
set -euo pipefail
# .env holds secrets: any file this script creates is readable by its owner only.
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
EXAMPLE="$ROOT/.env.example"
TARGET="$ROOT/.env"

if [ ! -f "$TARGET" ]; then
  cp "$EXAMPLE" "$TARGET"
  echo "created .env from .env.example"
fi

chmod 600 "$TARGET"

# Random local-only value: 32 alphanumeric characters.
random_value() {
  head -c 512 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | head -c 32
}

# Read the current value of KEY from .env (empty if unset). A value that starts with '#' is a
# comment that leaked into the value (an inline comment after KEY=), so it counts as unset.
current_value() {
  local key="$1" value
  value="$(grep -E "^${key}=" "$TARGET" | tail -n1 | cut -d= -f2- || true)"
  value="${value#"${value%%[![:space:]]*}"}"
  case "$value" in
    '#'*) value="" ;;
  esac
  printf '%s' "$value"
}

# Set KEY to VALUE in .env (in place, keeps the rest of the file). Appends KEY if it is absent.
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

# Add every key that .env.example has and .env lacks, so keys added to the example reach an
# existing .env. The added line is the example's line (blank for keys you supply yourself).
# Existing values are kept, except a comment that leaked into a value, which is reset.
if [ -s "$TARGET" ] && [ -n "$(tail -c1 "$TARGET")" ]; then
  echo >> "$TARGET"
fi
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    '' | '#'*) continue ;;
  esac
  key="${line%%=*}"
  if [ "$key" = "$line" ]; then
    continue
  fi
  if ! grep -qE "^${key}=" "$TARGET"; then
    printf '%s\n' "$line" >> "$TARGET"
    echo "added missing $key from .env.example"
  elif grep -qE "^${key}=[[:space:]]*#" "$TARGET"; then
    set_value "$key" "${line#*=}"
    echo "reset $key: cleared a comment that had leaked into its value"
  fi
done < "$EXAMPLE"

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
