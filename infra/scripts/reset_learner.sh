#!/usr/bin/env bash
# Restore a learner site from a snapshot and rotate every secret (task 3.20, spec section 9.3, G3.14).
# Usage: infra/scripts/reset_learner.sh SITE [FROM]   SITE = learner<N>.localhost, FROM = golden (default)
#        or clean-base. CT_SITE_SUFFIX replaces localhost (SITE = learner<N>.$CT_SITE_SUFFIX; unset = localhost).
# The latest FROM entry of data/work/backups/manifest.jsonl is checksum-verified before anything is
# restored. After the restore, rotate.py gives the site a new encryption_key, Administrator password and
# API keys; they go to .env as ERPNEXT_<SLUG>_* through env_set.py and the hand-off file is shredded.
# Prints elapsed seconds and counts only; no secret is printed or put on a command line.
set -euo pipefail
umask 077
START="$(date +%s)"

SITE="${1:-}"
FROM="${2:-golden}"
# CT_SITE_SUFFIX: the domain the learner sites live under (AWS: a real domain). Unset or empty keeps localhost.
SUFFIX="${CT_SITE_SUFFIX:-localhost}"
if ! [[ "$SUFFIX" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$ ]]; then
  echo "reset_learner: CT_SITE_SUFFIX must be a plain lower-case domain name" >&2
  exit 2
fi
SUFFIX_RE="${SUFFIX//./\\.}"
if ! [[ "$SITE" =~ ^learner[0-9]+\.${SUFFIX_RE}$ ]]; then
  echo "reset_learner: SITE must match ^learner[0-9]+\\.${SUFFIX_RE}\$" >&2
  exit 2
fi
case "$FROM" in clean-base|golden) ;; *) echo "reset_learner: FROM must be golden or clean-base" >&2; exit 2 ;; esac

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="$ROOT/.env"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f "$ROOT/infra/docker-compose.yml" --profile core --profile erp)
BACKUPS="$ROOT/data/work/backups"
OUT="$ROOT/data/work/erp-out"
MIN_FREE_GB="${CT_MIN_FREE_GB:-15}"
SLUG="$(printf '%s' "${SITE%."$SUFFIX"}" | tr 'a-z-' 'A-Z_')"

env_value() {
  grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true
}

# The .env read-modify-write is serialised with flock so parallel resets cannot lose each other's
# ERPNEXT_<SLUG>_* updates (env_set.py reads the whole file and rewrites it).
LOCK="$ROOT/data/work/.env.lock"
env_set_locked() {
  mkdir -p "$(dirname "$LOCK")"
  (
    flock 9
    python3 "$ROOT/infra/scripts/env_set.py" --file "$ENV_FILE" "$@"
  ) 9>"$LOCK"
}

# Test hook (tests/infra/test_reset_learner_lock.py): CT_RESET_LOCK_TEST_ENV=<temp env file> runs only the
# locked section against that file (JSON pairs from stdin, --prefix ERPNEXT_${SLUG}_), holds the lock for
# CT_RESET_LOCK_TEST_HOLD seconds first, and exits. The real .env is never touched.
if [ -n "${CT_RESET_LOCK_TEST_ENV:-}" ]; then
  ENV_FILE="$CT_RESET_LOCK_TEST_ENV"
  LOCK="$CT_RESET_LOCK_TEST_ENV.lock"
  (
    flock 9
    sleep "${CT_RESET_LOCK_TEST_HOLD:-0}"
    python3 "$ROOT/infra/scripts/env_set.py" --file "$ENV_FILE" --prefix "ERPNEXT_${SLUG}_" >/dev/null
  ) 9>"$LOCK"
  exit 0
fi

# 1. Disk guard. On a fresh clone data/work does not exist yet: measure its nearest existing
# parent, which is on the same disk.
guard_dir="$ROOT/data/work"
while [ ! -d "$guard_dir" ]; do guard_dir="$(dirname "$guard_dir")"; done
free_gb="$(df -BG --output=avail "$guard_dir" | tail -n1 | tr -dc '0-9')"
if [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  echo "reset_learner: only ${free_gb} GB free under data/work (need ${MIN_FREE_GB})" >&2
  exit 3
fi

# 2. Latest FROM snapshot, checksums verified before anything changes.
REL="$(python3 - "$BACKUPS/manifest.jsonl" "$FROM" <<'PY'
import json
import sys
from pathlib import Path

path, kind = sys.argv[1:3]
rows = [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()] if Path(path).exists() else []
rows = [r for r in rows if r.get("kind") == kind]
print(max(rows, key=lambda r: r["ts"])["dir"] if rows else "")
PY
)"
if [ -z "$REL" ]; then
  echo "reset_learner: no $FROM snapshot in data/work/backups/manifest.jsonl (run make snapshot KIND=$FROM)" >&2
  exit 1
fi
if ! (cd "$BACKUPS/$REL" && sha256sum --quiet -c SHA256SUMS); then
  echo "reset_learner: checksum mismatch in $REL; nothing restored" >&2
  exit 1
fi
db_file="$(cd "$BACKUPS/$REL" && ls -- *-database.sql.gz | head -n1)"
pub_file="$(cd "$BACKUPS/$REL" && ls -- *-files.tar 2>/dev/null | grep -v private | head -n1 || true)"
priv_file="$(cd "$BACKUPS/$REL" && ls -- *-private-files.tar 2>/dev/null | head -n1 || true)"

# 3. The site exists before the restore (its own admin password is replaced by rotate below).
bash "$ROOT/infra/scripts/new_site.sh" "$SITE" >/dev/null

# 4. Restore inside the backend container; the root password travels as an environment variable.
MARIADB_ROOT_PASSWORD="$(env_value ERPNEXT_DB_ROOT_PASSWORD)"
if [ -z "$MARIADB_ROOT_PASSWORD" ]; then
  echo "reset_learner: ERPNEXT_DB_ROOT_PASSWORD is empty in .env (run make env)" >&2
  exit 2
fi
export MARIADB_ROOT_PASSWORD SITE
export DB="/ct/backups/$REL/$db_file"
export PUB="${pub_file:+/ct/backups/$REL/$pub_file}"
export PRIV="${priv_file:+/ct/backups/$REL/$priv_file}"
"${COMPOSE[@]}" exec -T -e SITE -e MARIADB_ROOT_PASSWORD -e DB -e PUB -e PRIV backend bash -c '
  set -euo pipefail
  args=(--db-root-username root --db-root-password "$MARIADB_ROOT_PASSWORD" --force)
  [ -n "$PUB" ] && args+=(--with-public-files "$PUB")
  [ -n "$PRIV" ] && args+=(--with-private-files "$PRIV")
  bench --site "$SITE" restore "$DB" "${args[@]}" >/dev/null
'

# 5. Rotate: new encryption_key, Administrator password and API keys; secrets only in the hand-off file.
HANDOFF=".rotate-$SITE.json"
"${COMPOSE[@]}" exec -T backend bench --site "$SITE" execute ct_hooks.projection.rotate.run \
  --kwargs "{'out_path': '/ct/out/$HANDOFF'}" | tail -n1

# 6. Secrets to .env, then the hand-off file is destroyed.
env_set_locked --prefix "ERPNEXT_${SLUG}_" < "$OUT/$HANDOFF" >/dev/null
if command -v shred >/dev/null 2>&1; then shred -u "$OUT/$HANDOFF"; else rm -f "$OUT/$HANDOFF"; fi
"${COMPOSE[@]}" exec -T backend rm -f "/ct/out/$HANDOFF"

# 7. Fresh caches.
"${COMPOSE[@]}" exec -T backend bench --site "$SITE" clear-cache >/dev/null
echo "reset_learner: $SITE restored from $FROM ($REL) in $(( $(date +%s) - START )) s"
