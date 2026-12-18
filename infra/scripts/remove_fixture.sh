#!/usr/bin/env bash
# Phase 3, task 3.16: remove the fixture rows from ont (spec section 6.3; owner decision O2; ADR-17).
#
#   CONFIRM=yes bash infra/scripts/remove_fixture.sh
#
# Without CONFIRM=yes the script refuses (exit 2) and deletes nothing. It also refuses when less
# than 15 GB is free on the repository's disk (decision O5; exit 2).
#
# 1. Backup, in data/work/backups/fixture-<UTC time>/ (the directory is created; nothing is overwritten):
#    - one CSV per ont table with the rows of _src_system 'fixture' (header row included);
#    - external_id.csv: the external_id rows of the fixture object keys;
#    - openfoundry.dump: pg_dump -Fc of the open-foundry database;
#    - SHA256SUMS: sha256 of every other file in the directory.
# 2. One transaction: delete event_object and external_id rows of the fixture keys, then the fixture
#    rows table by table, children first (audit_record, action, exception, payment, invoice,
#    goods_receipt, purchase_requisition, po_item, purchase_order, email, process_event, material,
#    employee, supplier, legal_entity, then the fixture-only organization rows). One ops.load_run row
#    (step remove_fixture) records the counts, in the same transaction.
# 3. Prints the counts only. No value is printed.
#
# Order in the RUNBOOK (ADR-17): gate2 -> remove-fixture -> bridge -> gate3. make gate2 loads the
# fixture again, so the removal runs after it, never before.
#
# RESTORE (the backup is the only copy of the removed rows):
#   - ont: for each CSV, in reverse order of the deletion (organization first, audit_record last):
#       \copy ont.<table> FROM '<file>' WITH CSV HEADER
#     then the external_id.csv rows the same way. Restore event_object from the same database
#     dump if it is needed; it is not in a CSV.
#   - open-foundry: pg_restore --clean --if-exists -d <database> openfoundry.dump
# Both steps need the owner login of the container, the way this script runs them.
#
# The SQL runs in the postgres container as its owner login ($POSTGRES_USER inside the container),
# the same way make db-migrate does. No password is read from .env or printed.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MIN_FREE_GB=15
COMPOSE_FILE="$ROOT/infra/docker-compose.yml"
# The bridged object tables, in the deletion order of spec 6.3 (children first).
DELETE_ORDER=(audit_record action exception payment invoice goods_receipt purchase_requisition
  po_item purchase_order email process_event material employee supplier legal_entity)
# Every ont table that carries _src_system, for the backup (event_object is handled separately).
BACKUP_TABLES=(organization legal_entity supplier employee material purchase_order po_item
  purchase_requisition goods_receipt invoice payment email process_event exception action
  audit_record event_object)

die() {
  echo "remove_fixture: $*" >&2
  exit 2
}

dc() {
  env -u OPENFGA_STORE_ID docker compose --env-file "$ROOT/.env" -f "$COMPOSE_FILE" \
    --profile core --profile foundry "$@"
}

# psql in the core postgres container as its owner login. SQL arrives on stdin.
core_psql() {
  dc exec -T postgres sh -c 'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f -'
}

[ "${CONFIRM:-}" = "yes" ] || die "refusing: this deletes the fixture rows from ont. Set CONFIRM=yes."

free_gb="$(df -BG --output=avail "$ROOT" | tail -n 1 | tr -dc '0-9')"
if [ -z "$free_gb" ] || [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  die "D: free space below ${MIN_FREE_GB} GB (${free_gb:-unknown} GB free)"
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup="$ROOT/data/work/backups/fixture-$stamp"
mkdir -p "$backup"

# 1. Backup ---------------------------------------------------------------------------------------
for table in "${BACKUP_TABLES[@]}"; do
  printf '%s\n' "\\copy (SELECT * FROM ont.$table WHERE _src_system = 'fixture') TO STDOUT WITH CSV HEADER" \
    | core_psql > "$backup/$table.csv"
done

FIXTURE_KEYS="SELECT id FROM ont.organization WHERE _src_system = 'fixture'"
for table in legal_entity supplier employee material purchase_order po_item purchase_requisition \
  goods_receipt invoice payment email process_event exception action audit_record; do
  FIXTURE_KEYS="$FIXTURE_KEYS UNION ALL SELECT id FROM ont.$table WHERE _src_system = 'fixture'"
done
printf '%s\n' "\\copy (SELECT e.* FROM ont.external_id AS e WHERE e.object_key IN ($FIXTURE_KEYS)) TO STDOUT WITH CSV HEADER" \
  | core_psql > "$backup/external_id.csv"

dc exec -T postgresql sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  > "$backup/openfoundry.dump" || die "pg_dump of the open-foundry database failed"

(cd "$backup" && sha256sum $(ls | grep -v '^SHA256SUMS$') > SHA256SUMS)

# 2. Delete, in one transaction ---------------------------------------------------------------------
{
  echo "BEGIN;"
  echo "CREATE TEMP TABLE fixture_counts (name text PRIMARY KEY, n bigint NOT NULL) ON COMMIT DROP;"
  echo "CREATE TEMP TABLE fixture_keys AS $FIXTURE_KEYS ;"
  echo "INSERT INTO fixture_counts SELECT 'event_object', count(*) FROM ont.event_object WHERE _src_system = 'fixture';"
  echo "INSERT INTO fixture_counts SELECT 'external_id', count(*) FROM ont.external_id WHERE object_key IN (SELECT id FROM fixture_keys);"
  for table in "${DELETE_ORDER[@]}"; do
    echo "INSERT INTO fixture_counts SELECT '$table', count(*) FROM ont.$table WHERE _src_system = 'fixture';"
  done
  echo "INSERT INTO fixture_counts SELECT 'organization', count(*) FROM ont.organization WHERE _src_system = 'fixture';"
  echo "DELETE FROM ont.event_object WHERE _src_system = 'fixture';"
  echo "DELETE FROM ont.external_id WHERE object_key IN (SELECT id FROM fixture_keys);"
  for table in "${DELETE_ORDER[@]}"; do
    echo "DELETE FROM ont.$table WHERE _src_system = 'fixture';"
  done
  echo "DELETE FROM ont.organization WHERE _src_system = 'fixture';"
  echo "INSERT INTO ops.load_run (load_id, step, source_system, file_sha256, started_at, finished_at, status, counts)"
  echo "SELECT 'remove_fixture-$stamp', 'remove_fixture', 'fixture', NULL, now(), now(), 'ok',"
  echo "       jsonb_object_agg(name, jsonb_build_object('deleted', n)) FROM fixture_counts;"
  # The counts are read before COMMIT: fixture_counts is ON COMMIT DROP.
  echo "SELECT name, n AS deleted FROM fixture_counts ORDER BY name;"
  echo "COMMIT;"
} | core_psql

echo "remove_fixture: backup written to data/work/backups/fixture-$stamp (SHA256SUMS written)"
