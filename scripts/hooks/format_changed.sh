#!/usr/bin/env bash
# Formats the file Claude Code just edited. Receives the hook payload as JSON on stdin.
set -euo pipefail
file=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("tool_input",{}).get("file_path",""))')
[ -z "$file" ] || [ ! -f "$file" ] && exit 0
case "$file" in
  *.py) uv run ruff format "$file" >/dev/null 2>&1 && uv run ruff check --fix "$file" >/dev/null 2>&1 || true ;;
  *.ts|*.tsx|*.js|*.json|*.css) npx --no-install prettier --write "$file" >/dev/null 2>&1 || true ;;
esac
exit 0
