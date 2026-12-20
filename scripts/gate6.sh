#!/usr/bin/env bash
# Gate 6 acceptance (PHASE_6_PLAN section 2), run as `make gate6 < /dev/null`.
#
# 1. Prerequisites: `make gate5-setup` (the learner1 custom fields, test persons and authority seed), then
#    the target picker (tests/gate6/pick_target.py) that writes data/work/gate6/target.json.
# 2. Processes this script starts in the background, each in its own process group: the action service
#    and the outbox worker (tests/gate6/action_host.py: learner1 through the backend container, as Gate 5
#    does), the BFF (`python -m ct_webapi`) and `make web-preview` (the built bundle on :4173).
#    `make webapi` is not used: it sources .env again and would put the mock action URL back.
# 3. Checks: Playwright G6.1 (triage, hold, release), G6.5 (accessibility and keyboard), G6.4 (browser
#    timing), pytest tests/gate6 (G6.2 after-check, G6.6 boundaries), then the read-API timing G6.3.
# 4. Stops every process it started, and only those, on exit. Exit 0 only when every step passed.
# G6.7 (lint, unit tests, coverage) is run separately with make lint, make test-py and make test-web.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
export PATH="$HOME/.local/bin:$PATH"

EVID="$ROOT/data/work/gate6"
LOGS="$EVID/logs"
mkdir -p "$LOGS"

# .env, silently: the values are never echoed.
set -a
# shellcheck disable=SC1091
. ./.env 2>/dev/null
set +a

# Overrides for this run. The BFF must call the gate's action service on this host (not the Phase 0
# mock-actions container, which publishes 8099), so the gate's service listens on GATE6_ACTIONS_PORT.
export GATE6_ACTIONS_PORT="${GATE6_ACTIONS_PORT:-8098}"
export ACTIONS_URL="http://127.0.0.1:$GATE6_ACTIONS_PORT"
export WEBAPI_AUTH="dev"
export WEBAPI_PORT="${WEBAPI_PORT:-8090}"
export E2E_BASE_URL="http://127.0.0.1:4173"
export PLAYWRIGHT_HTML_OUTPUT_DIR="$EVID/playwright-report"

PIDS=()
declare -A RESULT
ORDER=()

port_busy() { (echo > "/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

stop_started() {
  local pid
  for pid in "${PIDS[@]}"; do
    kill -TERM -- "-$pid" 2>/dev/null
  done
  sleep 3
  for pid in "${PIDS[@]}"; do
    kill -KILL -- "-$pid" 2>/dev/null
  done
  wait 2>/dev/null
}
trap stop_started EXIT

start_process() {
  local name="$1"
  shift
  "$@" >"$LOGS/$name.log" 2>&1 </dev/null &
  local pid=$!
  PIDS+=("$pid")
  echo "started $name (process group $pid), log data/work/gate6/logs/$name.log"
  LAST_PID=$pid
}

wait_http() {
  local name="$1" url="$2" pid="$3" limit="$4" waited=0
  until curl -fsS -o /dev/null -m 5 "$url" 2>/dev/null; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "$name exited before it answered; last lines of its log:"
      tail -n 20 "$LOGS/$name.log"
      return 1
    fi
    if [ "$waited" -ge "$limit" ]; then
      echo "$name did not answer at $url within ${limit}s; last lines of its log:"
      tail -n 20 "$LOGS/$name.log"
      return 1
    fi
    sleep 3
    waited=$((waited + 3))
  done
  echo "$name answers at $url"
}

run_step() {
  local name="$1"
  shift
  ORDER+=("$name")
  echo "== $name: $*"
  "$@" >"$LOGS/$name.log" 2>&1 </dev/null
  local code=$?
  RESULT[$name]=$code
  if [ "$code" -eq 0 ]; then
    echo "   $name: pass"
  else
    echo "   $name: FAIL (exit $code), last lines of data/work/gate6/logs/$name.log:"
    tail -n 12 "$LOGS/$name.log" | sed 's/^/     /'
  fi
  return 0
}

playwright() {
  (cd "$ROOT/web" && corepack pnpm@9.15.4 exec playwright test "$@")
}

echo "== prerequisites"
run_step gate5-setup make gate5-setup
if [ "${RESULT[gate5-setup]}" -ne 0 ]; then
  echo "gate5-setup failed; Gate 6 cannot run on learner1 without it"
  exit 1
fi
run_step target-picker uv run python -m tests.gate6.pick_target
if [ "${RESULT[target-picker]}" -ne 0 ]; then
  echo "no target on learner1; nothing was planted or changed"
  exit 1
fi

echo "== ports"
for port in "$GATE6_ACTIONS_PORT" "$WEBAPI_PORT" 4173; do
  if port_busy "$port"; then
    echo "port $port is already in use by another process; this script does not stop processes it did not start"
    exit 1
  fi
done

set -m
echo "== starting the stack"
start_process actions-api uv run python -m tests.gate6.action_host api
ACTIONS_PID=$LAST_PID
start_process actions-worker uv run python -m tests.gate6.action_host worker
WORKER_PID=$LAST_PID
start_process webapi uv run python -m ct_webapi
WEBAPI_PID=$LAST_PID
start_process web-preview make web-preview
PREVIEW_PID=$LAST_PID

STACK_OK=0
wait_http actions-api "http://127.0.0.1:$GATE6_ACTIONS_PORT/health" "$ACTIONS_PID" 240 || STACK_OK=1
wait_http webapi "http://127.0.0.1:$WEBAPI_PORT/health" "$WEBAPI_PID" 240 || STACK_OK=1
wait_http web-preview "http://127.0.0.1:4173/api/users" "$PREVIEW_PID" 600 || STACK_OK=1
sleep 5
if ! kill -0 "$WORKER_PID" 2>/dev/null; then
  echo "actions-worker exited; last lines of its log:"
  tail -n 20 "$LOGS/actions-worker.log"
  STACK_OK=1
fi
if [ "$STACK_OK" -ne 0 ]; then
  echo "the stack did not start; see the logs above"
  exit 1
fi

run_step G6.1 playwright e2e/gate6-triage-hold-release.spec.ts
run_step G6.5 playwright e2e/gate6-a11y.spec.ts
run_step G6.4 playwright e2e/gate6-perf.spec.ts
run_step workbench-smoke playwright e2e/workbench.spec.ts
run_step G6.2-G6.6 uv run pytest -v --tb=short tests/gate6
run_step G6.3 uv run python -m tests.gate6.perf_inbox --requests 200 --out "$EVID/perf.json"

echo "== gate 6 summary (G6.7 is run separately)"
failed=0
for name in "${ORDER[@]}"; do
  if [ "${RESULT[$name]}" -eq 0 ]; then
    printf '  %-16s pass\n' "$name"
  else
    printf '  %-16s FAIL\n' "$name"
    failed=1
  fi
done
exit "$failed"
