#!/usr/bin/env bash
# Back up an ERPNext site as a named snapshot (task 3.20, PHASE_3_SPEC_PROJECTION section 9.2).
# Usage: infra/scripts/snapshot.sh KIND SITE     KIND = clean-base | golden
# Steps: disk guard, drain Repost Item Valuation (must reach 0 pending), bench backup with files into
# data/work/backups/KIND/<UTC ts>/, delete the site_config backup (it holds the site's encryption_key),
# write SHA256SUMS and append one line to data/work/backups/manifest.jsonl. Prints the directory and
# file sizes only; no secret is read or printed.
set -euo pipefail
umask 077

KIND="${1:-}"
SITE="${2:-}"
case "$KIND" in clean-base|golden) ;; *) echo "snapshot: KIND must be clean-base or golden" >&2; exit 2 ;; esac
if ! [[ "$SITE" =~ ^[a-z0-9-]+\.localhost$ ]]; then
  echo "snapshot: SITE must match ^[a-z0-9-]+\\.localhost\$" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE=(docker compose --env-file "$ROOT/.env" -f "$ROOT/infra/docker-compose.yml" --profile core --profile erp)
BACKUPS="$ROOT/data/work/backups"
MIN_FREE_GB="${CT_MIN_FREE_GB:-15}"

# 1. Disk guard (O5): the backups land on the data/work disk.
mkdir -p "$BACKUPS"
free_gb="$(df -BG --output=avail "$BACKUPS" | tail -n1 | tr -dc '0-9')"
if [ "$free_gb" -lt "$MIN_FREE_GB" ]; then
  echo "snapshot: only ${free_gb} GB free under data/work (need ${MIN_FREE_GB}); nothing written" >&2
  exit 3
fi

# 2. Drain: no Repost Item Valuation may be pending when the backup is taken (G3.13).
drain_out="$("${COMPOSE[@]}" exec -T backend bench --site "$SITE" execute ct_hooks.projection.drain.run)"
pending="$(printf '%s' "$drain_out" | tail -n1 | python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["pending"])')"
if [ "$pending" != "0" ]; then
  echo "snapshot: $pending repost entries still pending; nothing written" >&2
  exit 4
fi

# 3. Backup with files.
TS="$(date -u +%Y%m%dT%H%M%SZ)"
REL="$KIND/$TS"
mkdir -p "$BACKUPS/$REL"
"${COMPOSE[@]}" exec -T backend bench --site "$SITE" backup --with-files \
  --backup-path "/ct/backups/$REL" >/dev/null

# 4. The site_config backup carries the encryption_key: never kept (DESIGN section 5).
"${COMPOSE[@]}" exec -T backend sh -c "rm -f /ct/backups/$REL/*-site_config_backup.json"
find "$BACKUPS/$REL" -name '*-site_config_backup.json' -delete

# 5. Checksums and the manifest line.
(cd "$BACKUPS/$REL" && sha256sum -- * > SHA256SUMS)
INPUT="$ROOT/data/work/projection/input.jsonl"
python3 - "$BACKUPS" "$REL" "$KIND" "$SITE" "$TS" "$INPUT" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

backups, rel, kind, site, ts, input_path = sys.argv[1:7]
folder = Path(backups) / rel
files = {}
for line in (folder / "SHA256SUMS").read_text().splitlines():
    digest, name = line.split(maxsplit=1)
    files[name.lstrip("*")] = digest
source = Path(input_path)
input_sha = hashlib.sha256(source.read_bytes()).hexdigest() if source.exists() else None
entry = {
    "kind": kind,
    "site": site,
    "ts": ts,
    "dir": rel,
    "files": files,
    "erpnext": "v16.61.0",
    "repost_pending": 0,
    "input_sha256": input_sha,
}
with (Path(backups) / "manifest.jsonl").open("a") as out:
    out.write(json.dumps(entry, sort_keys=True) + "\n")
PY

echo "snapshot: $KIND of $SITE in data/work/backups/$REL"
(cd "$BACKUPS/$REL" && du -h -- * | sort -k2)
