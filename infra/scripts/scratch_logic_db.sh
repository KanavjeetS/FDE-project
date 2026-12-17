#!/usr/bin/env bash
# Phase 4, task 4.7: the scratch database for the logic layer (PHASE_4_PLAN section 7.1, 4.7).
#
#   create  drop both scratch databases, then build ct_logic_scratch_tpl from an empty database:
#           the init script (infra/postgres/init/001_schemas.sql), every migration in order
#           (0001..0011), and logic/tests/fixtures/ont_logic.sql, all in ONE transaction. Grants
#           CONNECT on the template to ct_app. The live tests copy the template per module.
#   drop    drop ct_logic_scratch and ct_logic_scratch_tpl (WITH FORCE).
#
# Only the two names above are ever touched. The dev database (PG_DB) is never named here.
# SQL runs in the postgres container as its own owner login ($POSTGRES_USER, inside the container),
# the same way `make db-migrate` does, so no password is read from .env or printed.
# A deadlock with another session is retried (three attempts).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TEMPLATE="ct_logic_scratch_tpl"
SCRATCH="ct_logic_scratch"
INIT="$ROOT/infra/postgres/init/001_schemas.sql"
FIXTURE="$ROOT/logic/tests/fixtures/ont_logic.sql"

usage() {
  echo "usage: scratch_logic_db.sh create|drop" >&2
  exit 2
}

# Refuse any other database name, whatever the caller passes.
check_name() {
  case "$1" in
    postgres | "$TEMPLATE" | "$SCRATCH") ;;
    *)
      echo "scratch_logic_db: refusing database name '$1' (allowed: $TEMPLATE, $SCRATCH)" >&2
      exit 1
      ;;
  esac
}

# Run a command in a service of the core profile (the same invocation the Makefile uses).
dc_exec() {
  env -u OPENFGA_STORE_ID docker compose --env-file "$ROOT/.env" \
    -f "$ROOT/infra/docker-compose.yml" --profile core exec -T "$@"
}

# psql in the container as its owner login. $1 = database (checked), extra psql flags, SQL on stdin.
psql_db() {
  local db="$1"
  shift
  check_name "$db"
  dc_exec postgres sh -c 'psql -X -q -v ON_ERROR_STOP=1 "$@" -U "$POSTGRES_USER" -d "$1"' sh "$db" "$@"
}

# Run the SQL file $2 against database $1, retrying a deadlock up to three times.
run_file() {
  local db="$1" file="$2" attempt err
  err="$(mktemp)"
  for attempt in 1 2 3; do
    if psql_db "$db" < "$file" 2> "$err"; then
      rm -f "$err"
      return 0
    fi
    if grep -q 'deadlock detected' "$err" && [ "$attempt" -lt 3 ]; then
      echo "scratch_logic_db: deadlock on attempt $attempt, retrying" >&2
      sleep 5
      continue
    fi
    cat "$err" >&2
    rm -f "$err"
    return 1
  done
}

drop_all() {
  local sqlfile
  sqlfile="$(mktemp)"
  printf 'DROP DATABASE IF EXISTS %s WITH (FORCE);\nDROP DATABASE IF EXISTS %s WITH (FORCE);\n' \
    "$SCRATCH" "$TEMPLATE" > "$sqlfile"
  run_file postgres "$sqlfile"
  rm -f "$sqlfile"
}

create() {
  [ -f "$INIT" ] || { echo "scratch_logic_db: missing $INIT" >&2; exit 1; }
  [ -f "$FIXTURE" ] || { echo "scratch_logic_db: missing $FIXTURE" >&2; exit 1; }

  drop_all

  local sqlfile build migrations count=0
  sqlfile="$(mktemp)"
  build="$(mktemp)"

  printf 'CREATE DATABASE %s;\n' "$TEMPLATE" > "$sqlfile"
  run_file postgres "$sqlfile"

  # One transaction (psql --single-transaction): the init script, the migrations in name order,
  # then the fixture. A failing file rolls the whole build back.
  {
    cat "$INIT"
    echo
    for migration in "$ROOT"/infra/postgres/migrations/*.sql; do
      cat "$migration"
      echo
      count=$((count + 1))
    done
    cat "$FIXTURE"
  } > "$build"

  local attempt err
  err="$(mktemp)"
  for attempt in 1 2 3; do
    if dc_exec postgres sh -c 'psql -X -q -v ON_ERROR_STOP=1 --single-transaction -U "$POSTGRES_USER" -d "$1"' sh "$TEMPLATE" < "$build" 2> "$err"; then
      break
    fi
    if grep -q 'deadlock detected' "$err" && [ "$attempt" -lt 3 ]; then
      echo "scratch_logic_db: deadlock while building the template, attempt $attempt, retrying" >&2
      sleep 5
      continue
    fi
    cat "$err" >&2
    rm -f "$err" "$sqlfile" "$build"
    exit 1
  done
  rm -f "$err"

  printf 'GRANT CONNECT ON DATABASE %s TO ct_app;\n' "$TEMPLATE" > "$sqlfile"
  run_file postgres "$sqlfile"
  rm -f "$sqlfile" "$build"

  echo "scratch_logic_db: built $TEMPLATE from init + $count migrations + fixture, in one transaction"
}

[ "$#" -eq 1 ] || usage

case "$1" in
  create) create ;;
  drop)
    drop_all
    echo "scratch_logic_db: dropped $SCRATCH and $TEMPLATE"
    ;;
  *) usage ;;
esac
