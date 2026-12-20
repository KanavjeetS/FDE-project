#!/usr/bin/env bash
# Local CI substitute (ADR-24 D1): runs the steps of .github/workflows/ci.yml "quality" job on a clean
# git worktree at HEAD and writes build/ci-local/<sha>.json (step exit codes + sha256 of the full log).
# Refuses a dirty tree. `make deploy ENV=staging` requires a green record for HEAD.
# Usage: scripts/ci_local.sh        (or: make ci-local)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$HOME/.local/bin:$PATH"

if [ -n "$(git status --porcelain)" ]; then
  echo "ci_local: working tree is dirty; commit or stash first (CI tests a commit, not a tree)" >&2
  exit 2
fi

SHA="$(git rev-parse HEAD)"
OUT_DIR="$ROOT/build/ci-local"
LOG="$OUT_DIR/$SHA.log"
REC="$OUT_DIR/$SHA.json"
TMP_PARENT="$(mktemp -d "${TMPDIR:-/tmp}/ci-local-XXXXXX")"
WT="$TMP_PARENT/wt"
mkdir -p "$OUT_DIR"
: > "$LOG"

cleanup() {
  git -C "$ROOT" worktree remove --force "$WT" > /dev/null 2>&1 || true
  rmdir "$TMP_PARENT" > /dev/null 2>&1 || true
}
trap cleanup EXIT

declare -a NAMES=() CODES=()

run_step() { # name, command...
  local name="$1"
  shift
  echo "::: step: $name" | tee -a "$LOG"
  ("$@") >> "$LOG" 2>&1
  local rc=$?
  echo "::: exit: $rc ($name)" | tee -a "$LOG"
  NAMES+=("$name")
  CODES+=("$rc")
  return 0
}

run_step "worktree" git worktree add --detach "$WT" "$SHA"
if [ "${CODES[0]}" -eq 0 ]; then
  cd "$WT"
  # Same steps, same order as ci.yml quality job.
  run_step "submodules" git submodule update --init --recursive
  run_step "install" bash -c 'corepack enable && uv sync --locked --all-packages && cd web && corepack pnpm@9.15.4 install --frozen-lockfile'
  run_step "pre-commit" uv run pre-commit run --all-files --show-diff-on-failure
  run_step "pytest-coverage-85" uv run pytest -q --cov --cov-report=term-missing
  run_step "ct_hooks-tests" uv run pytest -q --no-cov erpnext/ct_hooks/tests
  run_step "web-test" bash -c 'cd web && corepack pnpm@9.15.4 test'
  run_step "web-build" bash -c 'cd web && corepack pnpm@9.15.4 build'
fi
cd "$ROOT"

LOG_SHA="$(sha256sum "$LOG" | cut -d' ' -f1)"
GREEN=true
for c in "${CODES[@]}"; do
  [ "$c" -ne 0 ] && GREEN=false
done
{
  printf '{\n  "sha": "%s",\n  "finished_utc": "%s",\n  "log": "build/ci-local/%s.log",\n  "log_sha256": "%s",\n  "steps": [\n' \
    "$SHA" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SHA" "$LOG_SHA"
  last=$((${#NAMES[@]} - 1))
  for i in "${!NAMES[@]}"; do
    sep=","
    [ "$i" -eq "$last" ] && sep=""
    printf '    {"name": "%s", "exit": %s}%s\n' "${NAMES[$i]}" "${CODES[$i]}" "$sep"
  done
  printf '  ],\n  "green": %s\n}\n' "$GREEN"
} > "$REC"

echo "ci_local: sha=${SHA:0:8} green=$GREEN record=$REC"
[ "$GREEN" = true ]
