#!/usr/bin/env bash
# Phase 9, task 9.4 (PHASE_9_PLAN D7, gate G9.6): restore rehearsal. Tests: tests/infra/test_restore_scripts.py.
#
#   infra/scripts/restore_rehearsal.sh [--dry-run] [BACKUP_SET]
#   infra/scripts/restore_rehearsal.sh --validate-config FILE   checks a saved `docker compose config --format json`
#     BACKUP_SET  data/work/backups/full-<ts> (default: the newest one)
#     KEEP=1      keep the rehearsal stack and its volumes afterwards
#     RESTORE_PROJECT  compose project name (default ctrestore; must start with ctrestore, never ct)
#
# The rehearsal runs in its own compose project with its own volumes. The compose file pins the dev
# ERPNext volumes to the fixed names ct_db_data_v2 and ct_sites_v2, so this script writes an override file
# that renames the two volumes to ctrestore_db_data and ctrestore_sites, then checks the rendered config:
# every volume must be under the rehearsal project, and no dev volume name may appear. The dev stack must be
# stopped first (make down keeps its volumes); the script refuses while any ct container is running and never
# runs a command against the dev project. The dev site script and the .env writer are not used here: the
# rehearsal site gets a generated admin password that is never printed or stored.
#
# Steps, each timed: checksums; dev stack stopped; config guard; clean start of the rehearsal project;
# core and erp up; Postgres restore of controltower and the ont.* row counts; ERPNext golden restore and
# the Purchase Order, Purchase Invoice and Purchase Receipt counts. The total must be under 1800 s (G9.6).
# Counts and timings only; no secret is printed or put on a command line.
#
# Exit codes: 0 rehearsal passed, 1 a check or step failed or the budget was exceeded, 2 usage or a refused
# name or path, 3 the rendered config would touch a volume outside the rehearsal project.
set -euo pipefail
umask 077

BUDGET_S=1800
MIN_FREE_GB="${CT_MIN_FREE_GB:-15}"
DATABASE="controltower"
GOLDEN_SITE="${GOLDEN_SITE:-golden.localhost}"
PROJECT="${RESTORE_PROJECT:-ctrestore}"
KEEP="${KEEP:-0}"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKUPS="$ROOT/data/work/backups"
WORK="$ROOT/data/work/restore-rehearsal.$$"
OVERRIDE="$WORK/override.yml"
ONT_SQL="SELECT table_schema || '.' || table_name || ',' || (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_schema = 'ont' AND table_type = 'BASE TABLE' ORDER BY 1"

DRY_RUN=0
MODE=restore
SET_ARG=""
VALIDATE_FILE=""

show() { printf 'DRY-RUN: %s\n' "$*"; }
say() { printf 'restore_rehearsal: %s\n' "$*"; }
die() {
  local code="$1"
  shift
  echo "restore_rehearsal: $*" >&2
  exit "$code"
}
usage() {
  echo "usage: restore_rehearsal.sh [--dry-run] [BACKUP_SET] | --validate-config FILE   (KEEP=1 keeps the stack)" >&2
}

# Every rendered volume must sit under the rehearsal project and no dev volume name may appear.
validate_config() {
  python3 -I - "$1" "$PROJECT" <<'PY'
import json
import sys

path, project = sys.argv[1:3]
try:
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
except (OSError, ValueError):
    print("config guard: cannot read the rendered compose config", file=sys.stderr)
    raise SystemExit(3)
if not isinstance(config, dict) or config.get("name") != project:
    print(f"config guard: the rendered project is not {project}", file=sys.stderr)
    raise SystemExit(3)
forbidden = {"ct_db_data", "ct_db_data_v2", "ct_sites", "ct_sites_v2"}
volumes = config.get("volumes") or {}
outside = []
for key, spec in volumes.items():
    name = (spec or {}).get("name") or f"{project}_{key}"
    if name in forbidden or name.startswith("ct_") or not name.startswith(project + "_"):
        outside.append(key)
if outside:
    print(f"config guard: volumes outside {project}_: {', '.join(sorted(outside))}", file=sys.stderr)
    raise SystemExit(3)
print(f"config guard: {len(volumes)} volumes, all under {project}_")
PY
}

override_text() {
  printf 'volumes:\n  db_data:\n    name: %s_db_data\n  sites:\n    name: %s_sites\n' "$PROJECT" "$PROJECT"
}

# The rehearsal project only. The override file renames the two pinned dev volumes.
dc() {
  if [ "$DRY_RUN" = 1 ]; then
    show "docker compose -p $PROJECT --env-file .env -f infra/docker-compose.yml -f $OVERRIDE --profile core --profile erp $*"
    return 0
  fi
  env -u OPENFGA_STORE_ID docker compose -p "$PROJECT" --env-file "$ROOT/.env" \
    -f "$ROOT/infra/docker-compose.yml" -f "$OVERRIDE" --profile core --profile erp "$@"
}

# Poll a command until it succeeds or the timeout passes.
wait_until() {
  local seconds="$1" label="$2"
  shift 2
  if [ "$DRY_RUN" = 1 ]; then
    show "wait up to ${seconds}s for $label"
    return 0
  fi
  local deadline=$(( $(date +%s) + seconds ))
  until "$@" >/dev/null 2>&1; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      die 1 "timeout waiting for $label"
    fi
    sleep 5
  done
}

# The one-shot job of a service must exit 0 (create-site installs the default site on first start).
wait_for_job() {
  local service="$1" deadline id status code
  if [ "$DRY_RUN" = 1 ]; then
    show "wait for the $service job to exit 0 (docker ps -a --filter label=com.docker.compose.project=$PROJECT --filter label=com.docker.compose.service=$service)"
    return 0
  fi
  deadline=$(( $(date +%s) + 1800 ))
  while :; do
    id="$(docker ps -a -q --filter "label=com.docker.compose.project=$PROJECT" \
      --filter "label=com.docker.compose.service=$service" | head -n1)"
    if [ -n "$id" ]; then
      status="$(docker inspect -f '{{.State.Status}}' "$id")"
      if [ "$status" = exited ]; then
        code="$(docker inspect -f '{{.State.ExitCode}}' "$id")"
        [ "$code" = 0 ] || die 1 "$service exited with $code"
        return 0
      fi
    fi
    [ "$(date +%s)" -lt "$deadline" ] || die 1 "timeout waiting for the $service job"
    sleep 10
  done
}

# The newest full-<ts> set under data/work/backups, or nothing.
newest_set() {
  local candidate found=""
  for candidate in "$BACKUPS"/full-*; do
    if [ -d "$candidate" ]; then
      found="$candidate"
    fi
  done
  printf '%s' "$found"
}

# The exit status is passed in by the trap: reading $? inside a function gives an empty value here.
cleanup() {
  local rc="$1"
  if [ "$DRY_RUN" = 0 ]; then
    if [ "$rc" -eq 0 ] && [ "$KEEP" != 1 ]; then
      rm -rf "$WORK"
    elif [ "$rc" -ne 0 ] && [ -d "$WORK" ]; then
      say "stopped with exit $rc; the $PROJECT stack is left for inspection if it is up (tear down: docker compose -p $PROJECT down -v); scratch kept in $WORK"
    fi
  fi
  exit "$rc"
}
trap 'cleanup $?' EXIT

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --validate-config)
      [ $# -ge 2 ] || die 2 "--validate-config needs a FILE"
      MODE=validate
      VALIDATE_FILE="$2"
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    -*)
      echo "restore_rehearsal: unknown argument (use --dry-run, --validate-config FILE or a backup set)" >&2
      exit 2
      ;;
    *)
      [ -z "$SET_ARG" ] || die 2 "give one backup set"
      SET_ARG="$1"
      shift
      ;;
  esac
done

case "$KEEP" in
  0 | 1) ;;
  *) die 2 "KEEP must be 0 or 1" ;;
esac

# The rehearsal project is the only project this script ever names.
if ! [[ "$PROJECT" =~ ^ctrestore[a-z0-9-]*$ ]]; then
  die 2 "refused: the rehearsal project must start with ctrestore (the dev project ct is never used)"
fi

if [ "$MODE" = validate ]; then
  validate_config "$VALIDATE_FILE"
  exit 0
fi

# The backup set: an explicit argument, else the newest. Only full-<ts> directories under data/work/backups.
if [ -n "$SET_ARG" ]; then
  SET_DIR="$SET_ARG"
else
  SET_DIR="$(newest_set)"
  if [ -z "$SET_DIR" ]; then
    if [ "$DRY_RUN" = 1 ]; then
      SET_DIR="$BACKUPS/full-<newest>"
    else
      die 1 "no full-<ts> backup set under data/work/backups (run make backup-all)"
    fi
  fi
fi
case "$SET_DIR" in
  "$BACKUPS"/full-*) ;;
  *) die 2 "refused: the backup set must be a full-<ts> directory under data/work/backups" ;;
esac
REL="${SET_DIR#"$BACKUPS"/}"
case "$REL" in
  */*) die 2 "refused: the backup set must be a full-<ts> directory under data/work/backups" ;;
esac
if [ "$DRY_RUN" = 0 ]; then
  [ -d "$SET_DIR" ] || die 2 "refused: $REL is not a directory"
  for needed in SHA256SUMS controltower.dump ont_counts.csv erp_counts.json; do
    [ -f "$SET_DIR/$needed" ] || die 2 "refused: $REL lacks $needed"
  done
  [ -d "$SET_DIR/golden" ] || die 2 "refused: $REL lacks golden/"
  command -v docker >/dev/null 2>&1 || die 1 "docker is not on PATH"
fi

START="$(date +%s)"
LAST="$START"
mark() {
  if [ "$DRY_RUN" = 0 ]; then
    local now
    now="$(date +%s)"
    say "$1: $(( now - LAST )) s"
    LAST="$now"
  fi
}

free_gb="$(df -BG --output=avail "$ROOT/data/work" 2>/dev/null | tail -n1 | tr -dc '0-9' || true)"
if [ "$DRY_RUN" = 0 ] && [ -n "$free_gb" ] && [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  die 3 "only ${free_gb} GB free under data/work (need $MIN_FREE_GB)"
fi

# 1. Checksums before anything starts.
if [ "$DRY_RUN" = 1 ]; then
  show "cd $SET_DIR && sha256sum --quiet -c SHA256SUMS"
else
  (cd "$SET_DIR" && sha256sum --quiet -c SHA256SUMS) || die 1 "checksum mismatch in $REL; nothing restored"
  say "checksums of $REL verified"
fi

# 2. The dev stack must be stopped (its ports and RAM are needed here).
if [ "$DRY_RUN" = 1 ]; then
  show "docker ps -q --filter label=com.docker.compose.project=ct (must print nothing)"
else
  if [ -n "$(docker ps -q --filter label=com.docker.compose.project=ct)" ]; then
    die 2 "refused: the dev stack is running; stop it first (make down keeps its volumes)"
  fi
fi

# 3. The override file: the rehearsal's own volume names.
if [ "$DRY_RUN" = 1 ]; then
  show "write $OVERRIDE with:"
  override_text | while IFS= read -r line; do
    show "  $line"
  done
else
  mkdir -p "$WORK"
  override_text > "$OVERRIDE"
fi

# 4. The rendered config must put every volume under the rehearsal project.
if [ "$DRY_RUN" = 1 ]; then
  dc config --format json
  show "config guard: every rendered volume under ${PROJECT}_ (restore_rehearsal.sh --validate-config)"
else
  dc config --format json > "$WORK/config.json"
  validate_config "$WORK/config.json"
fi

# 5. A clean start of the rehearsal project only (its own volumes, never the dev ones).
dc down -v --remove-orphans

# 6. Core and erp up, then wait for each service.
dc up -d
wait_until 300 "postgres" dc exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
wait_until 600 "mariadb" dc exec -T db healthcheck.sh --connect --innodb_initialized
wait_until 600 "backend" dc exec -T backend bench --version
wait_for_job create-site
mark "stack up"

# 7. Postgres: restore controltower, then compare the ont.* row counts with the set.
if [ "$DRY_RUN" = 1 ]; then
  show "postgres: pg_restore --no-owner --clean --if-exists -d $DATABASE < $REL/controltower.dump"
  show "postgres: psql -At -d $DATABASE (ont.* row counts) > $WORK/ont_restored.csv and compare with $REL/ont_counts.csv"
else
  dc exec -T postgres sh -c 'pg_restore --no-owner --clean --if-exists -U "$POSTGRES_USER" -d "$1"' sh "$DATABASE" \
    < "$SET_DIR/controltower.dump"
  mark "postgres restore"
  dc exec -T postgres sh -c 'psql -X -At -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -c "$2"' sh "$DATABASE" "$ONT_SQL" \
    > "$WORK/ont_restored.csv"
  cmp -s "$WORK/ont_restored.csv" "$SET_DIR/ont_counts.csv" || die 1 "ont.* row counts differ from the backup set"
  say "ont.* row counts match the backup set"
fi

# 8. ERPNext: create the golden site in the rehearsal stack, restore the golden snapshot into it.
if [ "$DRY_RUN" = 1 ]; then
  show "backend: bench new-site $GOLDEN_SITE --db-root-password \$MARIADB_ROOT_PASSWORD --admin-password <random, not printed> (only if the site is absent)"
  show "backend: bench --site $GOLDEN_SITE restore /ct/backups/$REL/golden/<database>.sql.gz --db-root-username root --db-root-password \$MARIADB_ROOT_PASSWORD --force"
else
  DB_FILE="$(cd "$SET_DIR/golden" && ls -- *-database.sql.gz 2>/dev/null | head -n1 || true)"
  [ -n "$DB_FILE" ] || die 1 "no database dump in $REL/golden"
  PUB_FILE="$(cd "$SET_DIR/golden" && ls -- *-files.tar 2>/dev/null | grep -v private | head -n1 || true)"
  PRIV_FILE="$(cd "$SET_DIR/golden" && ls -- *-private-files.tar 2>/dev/null | head -n1 || true)"
  MARIADB_ROOT_PASSWORD="$(grep -E '^ERPNEXT_DB_ROOT_PASSWORD=' "$ROOT/.env" | tail -n1 | cut -d= -f2- || true)"
  [ -n "$MARIADB_ROOT_PASSWORD" ] || die 2 "ERPNEXT_DB_ROOT_PASSWORD is empty in .env (run make env)"
  # tr is stopped by SIGPIPE once head has its 32 bytes; that is expected, hence `|| true`.
  PW="$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32 || true)"
  SITE="$GOLDEN_SITE"
  DB="/ct/backups/$REL/golden/$DB_FILE"
  PUB="${PUB_FILE:+/ct/backups/$REL/golden/$PUB_FILE}"
  PRIV="${PRIV_FILE:+/ct/backups/$REL/golden/$PRIV_FILE}"
  export SITE MARIADB_ROOT_PASSWORD PW DB PUB PRIV

  dc exec -T -e SITE -e MARIADB_ROOT_PASSWORD -e PW backend bash -c '
    set -euo pipefail
    if [ -d "sites/$SITE" ]; then
      echo "site exists"
      exit 0
    fi
    bench new-site "$SITE" --mariadb-user-host-login-scope="%" --db-root-username root \
      --db-root-password "$MARIADB_ROOT_PASSWORD" --admin-password "$PW"
  ' >/dev/null
  dc exec -T -e SITE -e MARIADB_ROOT_PASSWORD -e DB -e PUB -e PRIV backend bash -c '
    set -euo pipefail
    args=(--db-root-username root --db-root-password "$MARIADB_ROOT_PASSWORD" --force)
    [ -n "$PUB" ] && args+=(--with-public-files "$PUB")
    [ -n "$PRIV" ] && args+=(--with-private-files "$PRIV")
    bench --site "$SITE" restore "$DB" "${args[@]}" >/dev/null
  '
  mark "erpnext restore"
fi

# 9. ERPNext document counts of the restored site against the set.
if [ "$DRY_RUN" = 1 ]; then
  for doctype in "Purchase Order" "Purchase Invoice" "Purchase Receipt"; do
    show "backend: bench --site $GOLDEN_SITE execute frappe.client.get_count --kwargs \"{'doctype': '$doctype'}\""
  done
else
  : > "$WORK/erp_restored.raw"
  for doctype in "Purchase Order" "Purchase Invoice" "Purchase Receipt"; do
    dc exec -T backend bench --site "$GOLDEN_SITE" execute frappe.client.get_count \
      --kwargs "{'doctype': '$doctype'}" | tail -n1 | sed "s/^/$doctype\t/" >> "$WORK/erp_restored.raw"
  done
  if ! python3 -I - "$SET_DIR/erp_counts.json" "$WORK/erp_restored.raw" "$GOLDEN_SITE" <<'PY'
import json
import sys

expected = json.load(open(sys.argv[1], encoding="utf-8"))
site = sys.argv[3]
if expected.get("site") != site:
    raise SystemExit(f"the set was taken from {expected.get('site')}, not {site}")
restored = {}
with open(sys.argv[2], encoding="utf-8") as handle:
    for line in handle:
        doctype, _, value = line.rstrip("\n").partition("\t")
        if not value.strip().isdigit():
            raise SystemExit(f"no integer count for {doctype}")
        restored[doctype] = int(value)
failed = False
for doctype, count in expected["counts"].items():
    got = restored.get(doctype)
    print(f"{doctype}: source {count}, restored {got}")
    failed = failed or got != count
raise SystemExit(1 if failed else 0)
PY
  then
    die 1 "ERPNext document counts differ from the backup set"
  fi
  mark "erpnext counts"
fi

# 10. The budget (G9.6: under 1800 s) and the teardown of the rehearsal project only.
if [ "$DRY_RUN" = 1 ]; then
  say "budget: elapsed_s must be under $BUDGET_S (dry run: not measured)"
else
  TOTAL=$(( $(date +%s) - START ))
  say "elapsed_s=$TOTAL (budget $BUDGET_S s)"
  [ "$TOTAL" -lt "$BUDGET_S" ] || die 1 "over the $BUDGET_S s budget (G9.6)"
fi

if [ "$KEEP" = 1 ]; then
  say "kept the $PROJECT stack and its volumes (KEEP=1)"
else
  dc down -v --remove-orphans
fi
if [ "$DRY_RUN" = 1 ]; then
  say "dry run: nothing started or restored"
else
  say "restore rehearsal passed for $REL"
fi
