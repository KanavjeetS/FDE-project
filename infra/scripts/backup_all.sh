#!/usr/bin/env bash
# Phase 9, task 9.4 (PHASE_9_PLAN D7): one checksummed backup set for the restore rehearsal and the
# staging data load. Tests: tests/infra/test_restore_scripts.py.
#
#   infra/scripts/backup_all.sh [--dry-run]
#   UPLOAD=1 CT_BACKUP_BUCKET=<bucket> ...   also copies the set to s3://<bucket>/backups/ (Track B, owner approves)
#
# Writes data/work/backups/full-<UTC ts>/ with:
#   controltower.dump   pg_dump -Fc of controltower, schema trainer left out (trainer data stays on the laptop)
#   ont_counts.csv      row count of every ont.* table
#   golden/, clean-base/  the newest golden and clean-base site snapshots (snapshot.sh), copied whole
#   erp_counts.json     Purchase Order, Purchase Invoice and Purchase Receipt counts of the golden site
#   manifest.json       the set's metadata: timestamps, snapshot directories, counts
#   SHA256SUMS          checksums of every other file in the set
# The marking copy (ct_marking) is never dumped. Nothing named hidden, answer_key or trainer is uploaded.
# Needs the core stack up, and the erp stack with the golden site (make project). Prints the elapsed
# seconds and the sizes only; no secret is read or printed.
#
# Exit codes: 0 done, 1 a step failed, 2 usage or a refused setting, 3 refused for disk space.
set -euo pipefail
umask 077
START="$(date +%s)"

DATABASE="controltower"
GOLDEN_SITE="${GOLDEN_SITE:-golden.localhost}"
MIN_FREE_GB="${CT_MIN_FREE_GB:-15}"
UPLOAD="${UPLOAD:-0}"
GIB=$(( 1024 * 1024 * 1024 ))

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKUPS="$ROOT/data/work/backups"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
SET="$BACKUPS/full-$TS"
WORK="$SET"

DRY_RUN=0
ONT_SQL="SELECT table_schema || '.' || table_name || ',' || (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_schema = 'ont' AND table_type = 'BASE TABLE' ORDER BY 1"

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help)
      echo "usage: backup_all.sh [--dry-run]   (UPLOAD=1 with CT_BACKUP_BUCKET also copies the set to S3)" >&2
      exit 0
      ;;
    *)
      echo "backup_all: unknown argument (use --dry-run)" >&2
      exit 2
      ;;
  esac
done

show() { printf 'DRY-RUN: %s\n' "$*"; }
say() { printf 'backup_all: %s\n' "$*"; }
die() {
  local code="$1"
  shift
  echo "backup_all: $*" >&2
  exit "$code"
}

case "$UPLOAD" in
  0 | 1) ;;
  *) die 2 "UPLOAD must be 0 or 1" ;;
esac
if [ "$UPLOAD" = 1 ] && [ -z "${CT_BACKUP_BUCKET:-}" ]; then
  die 2 "refused: UPLOAD=1 needs CT_BACKUP_BUCKET (the S3 bucket for backups)"
fi

# One command in a service of the core or erp profile (the invocation the other scripts use).
dc_exec() {
  env -u OPENFGA_STORE_ID docker compose --env-file "$ROOT/.env" \
    -f "$ROOT/infra/docker-compose.yml" --profile core --profile erp exec -T "$@"
}

# The newest manifest directory of a snapshot kind (golden or clean-base), or nothing.
latest_snapshot() {
  python3 -I - "$BACKUPS/manifest.jsonl" "$1" <<'PY'
import json
import sys
from pathlib import Path

path, kind = sys.argv[1:3]
source = Path(path)
rows = []
if source.exists():
    rows = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
rows = [row for row in rows if row.get("kind") == kind or str(row.get("dir", "")).startswith(kind + "/")]
print(max(rows, key=lambda row: row["ts"])["dir"] if rows else "")
PY
}

# 1. Preconditions: the stack, disk space, the snapshots to copy.
if [ "$DRY_RUN" = 1 ]; then
  show "docker compose exec -T postgres pg_isready -d $DATABASE"
else
  command -v docker >/dev/null 2>&1 || die 1 "docker is not on PATH"
  dc_exec postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null' \
    || die 1 "the core stack is not up (make up-core first)"
fi

probe="$ROOT"
[ -d "$BACKUPS" ] && probe="$BACKUPS"
free_gb="$(df -BG --output=avail "$probe" | tail -n1 | tr -dc '0-9')"
if [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  if [ "$DRY_RUN" = 1 ]; then
    show "disk guard: $free_gb GB free would be below $MIN_FREE_GB GB"
  else
    die 3 "only ${free_gb} GB free under data/work (need $MIN_FREE_GB); nothing written"
  fi
fi

GOLDEN_REL="$(latest_snapshot golden)"
CLEAN_REL="$(latest_snapshot clean-base)"
if [ -z "$GOLDEN_REL" ] || [ -z "$CLEAN_REL" ]; then
  if [ "$DRY_RUN" = 1 ]; then
    GOLDEN_REL="${GOLDEN_REL:-golden/<newest>}"
    CLEAN_REL="${CLEAN_REL:-clean-base/<newest>}"
  else
    die 1 "no golden or clean-base snapshot in data/work/backups/manifest.jsonl (run make snapshot KIND=golden and KIND=clean-base)"
  fi
fi

# 2. The set directory.
if [ "$DRY_RUN" = 1 ]; then
  show "mkdir -p $SET/golden $SET/clean-base"
else
  mkdir -p "$SET/golden" "$SET/clean-base"
fi

# 3. Database dump, trainer schema left out.
if [ "$DRY_RUN" = 1 ]; then
  show "postgres: pg_dump -Fc --exclude-schema=trainer -d $DATABASE > $SET/controltower.dump"
else
  dc_exec postgres sh -c 'pg_dump -Fc --exclude-schema=trainer -U "$POSTGRES_USER" -d "$1"' sh "$DATABASE" \
    > "$SET/controltower.dump"
fi

# 4. Row counts of the ontology tables.
if [ "$DRY_RUN" = 1 ]; then
  show "postgres: psql -At -d $DATABASE -c \"$ONT_SQL\" > $SET/ont_counts.csv"
else
  dc_exec postgres sh -c 'psql -X -At -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -c "$2"' sh "$DATABASE" "$ONT_SQL" \
    > "$SET/ont_counts.csv"
fi

# 5. ERPNext document counts of the golden site.
ERP_RAW="$WORK/erp_counts.raw"
for doctype in "Purchase Order" "Purchase Invoice" "Purchase Receipt"; do
  if [ "$DRY_RUN" = 1 ]; then
    show "backend: bench --site $GOLDEN_SITE execute frappe.client.get_count --kwargs \"{'doctype': '$doctype'}\" (last line) >> $ERP_RAW"
  else
    dc_exec backend bench --site "$GOLDEN_SITE" execute frappe.client.get_count \
      --kwargs "{'doctype': '$doctype'}" | tail -n1 | sed "s/^/$doctype\t/" >> "$ERP_RAW"
  fi
done

# 6. Copy the newest snapshots whole.
if [ "$DRY_RUN" = 1 ]; then
  show "cp -a $BACKUPS/$GOLDEN_REL/. $SET/golden/"
  show "cp -a $BACKUPS/$CLEAN_REL/. $SET/clean-base/"
else
  cp -a "$BACKUPS/$GOLDEN_REL/." "$SET/golden/"
  cp -a "$BACKUPS/$CLEAN_REL/." "$SET/clean-base/"
fi

# 7. erp_counts.json and manifest.json.
if [ "$DRY_RUN" = 1 ]; then
  show "write $SET/erp_counts.json and $SET/manifest.json (golden $GOLDEN_SITE, snapshots $GOLDEN_REL and $CLEAN_REL)"
else
  python3 -I - "$SET" "$TS" "$DATABASE" "$GOLDEN_SITE" "$GOLDEN_REL" "$CLEAN_REL" <<'PY'
import json
import sys
from pathlib import Path

folder, ts, database, site, golden, clean = sys.argv[1:7]
base = Path(folder)
counts = {}
for line in (base / "erp_counts.raw").read_text(encoding="utf-8").splitlines():
    doctype, _, value = line.partition("\t")
    if not value.strip().isdigit():
        raise SystemExit(f"backup_all: no integer count for {doctype}")
    counts[doctype] = int(value)
ont = {}
for line in (base / "ont_counts.csv").read_text(encoding="utf-8").splitlines():
    table, _, value = line.partition(",")
    ont[table] = int(value)
(base / "erp_counts.raw").unlink()
(base / "erp_counts.json").write_text(
    json.dumps({"site": site, "counts": counts}, sort_keys=True, indent=1) + "\n", encoding="utf-8"
)
manifest = {
    "ts": ts,
    "database": database,
    "trainer_schema": "excluded",
    "golden_site": site,
    "golden_snapshot": golden,
    "clean_base_snapshot": clean,
    "ont_tables": len(ont),
    "ont_rows": sum(ont.values()),
    "erp_counts": counts,
}
(base / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=1) + "\n", encoding="utf-8")
PY
fi

# 8. Checksums of every file in the set.
if [ "$DRY_RUN" = 1 ]; then
  show "cd $SET && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS"
else
  (cd "$SET" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
fi

# 9. Upload (Track B). The set is checked for files that must never leave the laptop.
if [ "$UPLOAD" = 1 ]; then
  if [ "$DRY_RUN" = 1 ]; then
    show "check the set holds no hidden, answer_key or trainer file"
    show "aws s3 cp --recursive $SET s3://$CT_BACKUP_BUCKET/backups/full-$TS/"
  else
    leaked="$(cd "$SET" && find . -type f \( -iname '*hidden*' -o -iname '*answer_key*' -o -path '*trainer*' \) | sed -n 1p || true)"
    [ -z "$leaked" ] || die 2 "refused: the set holds a file that must not be uploaded; nothing was sent"
    aws s3 cp --recursive "$SET" "s3://$CT_BACKUP_BUCKET/backups/full-$TS/"
    say "uploaded the set to s3://$CT_BACKUP_BUCKET/backups/full-$TS/"
  fi
fi

if [ "$DRY_RUN" = 1 ]; then
  say "dry run: nothing written; elapsed_s=0 (dry run)"
else
  say "full-$TS written to data/work/backups; elapsed_s=$(( $(date +%s) - START ))"
  (cd "$SET" && du -h -- * | sort -k2)
fi
