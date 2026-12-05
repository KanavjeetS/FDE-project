#!/usr/bin/env bash
# Wait until compose services are ready, after `docker compose up -d` (without --wait).
# `docker compose up --wait` treats one-shot jobs that exit 0 as failures, so the Makefile
# starts the stack detached and then calls this script. Tests: tests/infra/test_wait_stack.py.
#
# Usage: wait_stack.sh <timeout_seconds> <kind:service>...
#   healthy:svc  container is healthy, or running when it has no healthcheck
#   running:svc  container is running
#   exit0:svc    one-shot job that exited with code 0 (fails at once on any other exit code)
# A long-running service (healthy or running) that has exited fails at once, and so does a
# container that stays in "restarting" for MAX_RESTARTING_POLLS polls in a row (a crash loop).
# WAIT_POLL_SECONDS sets the poll interval (default 3; the tests use 0).
set -euo pipefail

MAX_RESTARTING_POLLS=5
POLL_SECONDS="${WAIT_POLL_SECONDS:-3}"

if [ "$#" -lt 1 ]; then
  echo "usage: wait_stack.sh <timeout_seconds> <kind:service>..." >&2
  exit 2
fi
timeout="$1"
shift
deadline=$(( $(date +%s) + timeout ))

for spec in "$@"; do
  kind="${spec%%:*}"
  svc="${spec#*:}"
  case "$kind" in
    healthy | running | exit0) ;;
    *)
      echo "unknown kind '$kind' in '$spec' (use healthy, running or exit0)" >&2
      exit 2
      ;;
  esac
  name="ct-${svc}-1"
  restarting=0
  while :; do
    status=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
    health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null || echo missing)

    if [ "$status" = restarting ]; then
      restarting=$(( restarting + 1 ))
      if [ "$restarting" -ge "$MAX_RESTARTING_POLLS" ]; then
        echo "$svc keeps restarting (crash loop); check its logs" >&2
        exit 1
      fi
    else
      restarting=0
    fi

    if [ "$kind" != exit0 ] && { [ "$status" = exited ] || [ "$status" = dead ]; }; then
      code=$(docker inspect -f '{{.State.ExitCode}}' "$name" 2>/dev/null || echo '?')
      echo "$svc exited with $code before it was ready" >&2
      exit 1
    fi

    case "$kind" in
      healthy)
        if [ "$health" = healthy ] || { [ "$health" = none ] && [ "$status" = running ]; }; then
          break
        fi
        ;;
      running)
        if [ "$status" = running ]; then
          break
        fi
        ;;
      exit0)
        if [ "$status" = exited ]; then
          code=$(docker inspect -f '{{.State.ExitCode}}' "$name")
          if [ "$code" = 0 ]; then
            break
          fi
          echo "$svc exited with $code" >&2
          exit 1
        fi
        ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo "timeout waiting for $svc ($kind; status=$status health=$health)" >&2
      exit 1
    fi
    sleep "$POLL_SECONDS"
  done
done
echo "stack ready: $*"
