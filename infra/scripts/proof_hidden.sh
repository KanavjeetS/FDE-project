#!/usr/bin/env bash
# Phase 9, task 9.1: the hidden-set proof run (PHASE_9_PLAN D6, gate G9.1). Tests: tests/infra/test_proof_hidden.py.
#
#   infra/scripts/proof_hidden.sh [--dry-run]     KEEP=1 keeps ct_marking afterwards
#
# Steps, in order:
#   1. Preconditions: the core stack is up; ct_marking does not exist yet; free disk under the repo
#      is at least the learner database size plus 15 GB.
#   2. CREATE DATABASE ct_marking TEMPLATE controltower. The learner database is only read.
#   3. The hidden set is planted in the marking copy only: ct_trainer.run apply, check and key with
#      --set hidden --dsn-env CT_MARKING_DB. The hidden selection must already exist (select uses the
#      learner database and is run once by the owner, not here).
#   4. ct_logic.run --as-of end against the marking copy, two labels: noer (--resolve-entities false)
#      and a (default). The exports go to a scratch directory under data/work and are removed at exit.
#   5. ct_trainer.score per label with PG_DB=ct_marking: the scorer resolves case scopes from the
#      database it is pointed at, and the hidden targets exist only in the marking copy. The scorer writes
#      trainer/runs/gate4-end-<sha8>.json and appends to trainer/MISS_LOG.md; this script renames each
#      run record to trainer/runs/proof-hidden-<sha8>.json.
#   6. DROP DATABASE ct_marking WITH (FORCE), unless KEEP=1.
#
# Rules: no rule, tolerance or setting is changed because of a hidden-set result. Misses are logged by
# the scorer as unclassified rows for a person to classify later. Hidden data is written only to ct_marking.
# Output: step names and the scorer's count lines only; no case ids, keys, seeds or values are printed.
# Exit codes: 0 the run completed (misses are logged, they are not failures), 1 a step failed,
# 2 usage or a refused name, 3 refused for disk space.
set -euo pipefail
umask 077

LEARNER_DB="controltower"
MARKING_DB="ct_marking"
MARKING_VAR="CT_MARKING_DB"
MIN_FREE_BYTES=$(( 15 * 1024 * 1024 * 1024 ))
GIB=$(( 1024 * 1024 * 1024 ))

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TRAINER_DIR="$ROOT/trainer"
RUNS_DIR="$TRAINER_DIR/runs"
KEY="$TRAINER_DIR/answer_key_hidden.json"
WORK="$ROOT/data/work/proof-hidden.$$"

DRY_RUN=0
CREATED=0
KEEP="${KEEP:-0}"

usage() {
  echo "usage: proof_hidden.sh [--dry-run]   (KEEP=1 keeps $MARKING_DB; DRY_RUN_DB_BYTES sets the dry-run size)" >&2
}

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "proof_hidden: unknown argument (use --dry-run)" >&2
      usage
      exit 2
      ;;
  esac
done

case "$KEEP" in
  0 | 1) ;;
  *)
    echo "proof_hidden: KEEP must be 0 or 1" >&2
    exit 2
    ;;
esac

show() { printf 'DRY-RUN: %s\n' "$*"; }
say() { printf 'proof_hidden: %s\n' "$*"; }
die() {
  local code="$1"
  shift
  echo "proof_hidden: $*" >&2
  exit "$code"
}

# Refuse the learner database as the target of any hidden write.
refuse_learner_name() {
  if [ "$1" = "$LEARNER_DB" ]; then
    die 2 "refused: $LEARNER_DB is the learner database; hidden writes go to $MARKING_DB only"
  fi
}

# One command in the postgres service of the core profile (the same invocation scratch_logic_db.sh uses).
dc_exec() {
  env -u OPENFGA_STORE_ID docker compose --env-file "$ROOT/.env" \
    -f "$ROOT/infra/docker-compose.yml" --profile core exec -T "$@"
}

# DDL and the marking-copy grants run on the postgres database only; the SQL comes from this file.
pg_admin() {
  local sql="$1"
  if [ "$DRY_RUN" = 1 ]; then
    show "psql postgres: $sql"
    return 0
  fi
  dc_exec postgres sh -c 'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -c "$2"' sh postgres "$sql"
}

# Run a command in a directory. Dry run prints it instead.
in_dir() {
  local dir="$1"
  shift
  if [ "$DRY_RUN" = 1 ]; then
    show "(cd $dir) $*"
    return 0
  fi
  (cd "$dir" && "$@")
}

# ct_trainer.run for the hidden set. Every hidden write goes to the marking copy named by CT_MARKING_DB.
hidden_trainer() {
  refuse_learner_name "$MARKING_DB"
  in_dir "$TRAINER_DIR" env "$MARKING_VAR=$MARKING_DB" PYTHONPATH=. \
    uv run python -m ct_trainer.run "$1" --set hidden --dsn-env "$MARKING_VAR"
}

# ct_trainer.score for one label, then the run record gets the proof-hidden name.
score_label() {
  local label="$1" export_file="$2" rc=0 sha8 src dst
  refuse_learner_name "$MARKING_DB"
  in_dir "$TRAINER_DIR" env PG_DB="$MARKING_DB" PYTHONPATH=. \
    uv run python -m ct_trainer.score --export "$export_file" --key "$KEY" --label "$label" --as-of end || rc=$?
  # 0: no miss. 1: misses, which the scorer logs; a proof run expects some. Anything else failed.
  if [ "$rc" -gt 1 ]; then
    die 1 "scoring the $label export failed (exit $rc)"
  fi
  if [ "$DRY_RUN" = 1 ]; then
    show "mv trainer/runs/gate4-end-<sha8>.json trainer/runs/proof-hidden-<sha8>.json ($label)"
    return 0
  fi
  sha8="$(sha256sum "$export_file" | cut -c1-8)"
  src="$RUNS_DIR/gate4-end-$sha8.json"
  dst="$RUNS_DIR/proof-hidden-$sha8.json"
  [ -f "$src" ] || die 1 "no run record for the $label export was written"
  mv "$src" "$dst"
  say "run record for label $label: trainer/runs/proof-hidden-$sha8.json"
}

drop_marking() {
  pg_admin "DROP DATABASE IF EXISTS $MARKING_DB WITH (FORCE)"
  CREATED=0
}

# The exit status is passed in by the trap: reading $? inside a function gives an empty value here.
cleanup() {
  local rc="$1"
  if [ "$CREATED" = 1 ] && [ "$KEEP" != 1 ]; then
    pg_admin "DROP DATABASE IF EXISTS $MARKING_DB WITH (FORCE)" || say "warning: could not drop $MARKING_DB; drop it by hand"
    CREATED=0
  fi
  if [ "$DRY_RUN" = 0 ] && [ -d "$WORK" ]; then
    rm -rf "$WORK"
  fi
  exit "$rc"
}
trap 'cleanup $?' EXIT

refuse_learner_name "$MARKING_DB"

# 1. Preconditions.
if [ "$DRY_RUN" = 1 ]; then
  show "docker compose exec -T postgres pg_isready"
else
  command -v docker >/dev/null 2>&1 || die 1 "docker is not on PATH"
  command -v uv >/dev/null 2>&1 || die 1 "uv is not on PATH"
  dc_exec postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null' \
    || die 1 "the core stack is not up (make up-core first)"
fi

if [ "$DRY_RUN" = 1 ]; then
  show "psql postgres: SELECT count(*) FROM pg_database WHERE datname = '$MARKING_DB' (must be 0)"
  exists=0
else
  exists="$(dc_exec postgres sh -c 'psql -X -At -U "$POSTGRES_USER" -d "$1" -c "$2"' sh postgres \
    "SELECT count(*) FROM pg_database WHERE datname = '$MARKING_DB'")"
fi
[ "$exists" = 0 ] || die 2 "refused: $MARKING_DB already exists; drop it first so the copy starts from the template"

if [ "$DRY_RUN" = 1 ]; then
  show "psql controltower: SELECT pg_database_size('$LEARNER_DB')"
  db_bytes="${DRY_RUN_DB_BYTES:-0}"
else
  db_bytes="$(dc_exec postgres sh -c 'psql -X -At -U "$POSTGRES_USER" -d "$1" -c "$2"' sh "$LEARNER_DB" \
    "SELECT pg_database_size('$LEARNER_DB')")"
fi
[[ "$db_bytes" =~ ^[0-9]+$ ]] || die 1 "could not read the size of $LEARNER_DB"

probe="$ROOT"
[ -d "$ROOT/data/work" ] && probe="$ROOT/data/work"
if [ "$DRY_RUN" = 1 ] && [ -n "${DRY_RUN_FREE_BYTES:-}" ]; then
  # Fixtures may model low or ample disk on a dry run. A real clone always measures df.
  free_bytes="$DRY_RUN_FREE_BYTES"
else
  free_bytes="$(df -B1 --output=avail "$probe" | tail -n1 | tr -dc '0-9')"
fi
[[ "$free_bytes" =~ ^[0-9]+$ ]] || die 1 "could not read free disk space"
need=$(( db_bytes + MIN_FREE_BYTES ))
if [ "$free_bytes" -lt "$need" ]; then
  die 3 "refused: $(( free_bytes / GIB )) GB free; need the $LEARNER_DB size ($(( db_bytes / GIB )) GB) plus 15 GB"
fi

if [ "$DRY_RUN" = 1 ]; then
  show "mkdir -p $WORK"
else
  mkdir -p "$WORK"
fi

# 2. The marking copy from the learner template.
pg_admin "CREATE DATABASE $MARKING_DB TEMPLATE $LEARNER_DB"
CREATED=1
pg_admin "GRANT CONNECT ON DATABASE $MARKING_DB TO ct_trainer_login, ct_app"
say "created $MARKING_DB from the $LEARNER_DB template"

# 3. Plant and key the hidden set in the marking copy.
hidden_trainer apply
hidden_trainer check
hidden_trainer key
say "hidden set planted in $MARKING_DB, checked and keyed"

# 4. Logic on the marking copy, two labels.
in_dir "$ROOT" env PG_DB="$MARKING_DB" uv run python -m ct_logic.run --as-of end \
  --resolve-entities false --export "$WORK/noer.jsonl"
in_dir "$ROOT" env PG_DB="$MARKING_DB" uv run python -m ct_logic.run --as-of end \
  --export "$WORK/a.jsonl"

# 5. Score each label. The scorer prints counts only.
score_label noer "$WORK/noer.jsonl"
score_label a "$WORK/a.jsonl"

# 6. Drop the marking copy unless KEEP=1.
if [ "$KEEP" = 1 ]; then
  say "kept $MARKING_DB (KEEP=1); drop it with DROP DATABASE $MARKING_DB WITH (FORCE)"
else
  drop_marking
fi
say "hidden proof run complete; counts are in the scorer lines above"
