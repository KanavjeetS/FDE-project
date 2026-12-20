#!/usr/bin/env bash
# Deploy HEAD to staging (ADR-24 D5). Refuses unless build/ci-local/<HEAD sha>.json is green
# (or CT_CI_VERIFIED=1, set only by .github/workflows/deploy-staging.yml after its quality job).
# Steps: build release tarball -> upload to s3://<artifacts>/releases/<sha>.tar.gz -> SSM Run Command
# on every host runs infra/deploy/host_release.sh.
# Usage: infra/deploy/deploy.sh [staging] [--dry-run]
# Env:   CT_ARTIFACTS_BUCKET, CT_INSTANCE_IDS (else read from terraform output), CT_REGION, CT_CI_LOCAL_DIR
set -euo pipefail
# shellcheck source=infra/deploy/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
parse_common_args "$@"
[ "${#REST_ARGS[@]}" -eq 0 ] || die "unknown argument: ${REST_ARGS[0]}"

ROOT="$(repo_root)"
cd "$ROOT"
SHA="${CT_DEPLOY_SHA:-$(git rev-parse HEAD)}"

# Gate: a green local CI record for exactly this commit.
if [ "${CT_CI_VERIFIED:-}" = 1 ]; then
  echo "deploy: CT_CI_VERIFIED=1 (CI quality job passed); skipping the ci-local record check"
else
  REC="${CT_CI_LOCAL_DIR:-$ROOT/build/ci-local}/$SHA.json"
  [ -f "$REC" ] || die "no CI record for HEAD ${SHA:0:12} at $REC; run 'make ci-local' first"
  grep -Eq '"green"[[:space:]]*:[[:space:]]*true' "$REC" || die "CI record for ${SHA:0:12} is not green; fix and re-run 'make ci-local'"
  if [ "$DRY_RUN" != 1 ] && [ -n "$(git status --porcelain)" ]; then
    die "working tree is dirty; the release is built from the committed tree only"
  fi
fi

BUCKET="$(resolve_bucket)"
INSTANCES="$(resolve_instances)"
TARBALL="${TMPDIR:-/tmp}/ct-release-$SHA.tar.gz"
KEY="releases/$SHA.tar.gz"

echo "deploy: env=$DEPLOY_ENV sha=${SHA:0:12} bucket=$BUCKET region=$CT_REGION"

# Release tarball: tracked files incl. submodules; never trainer/, data/, .env files or scoring files
# (the grep below is a protective filter for these; scripts/check_course_pack.py allowlists it).
if [ "$DRY_RUN" = 1 ]; then
  echo "DRY-RUN: git ls-files --recurse-submodules -z | grep -zEv <excludes: trainer/ data/ .env answer_key*> | tar --null -T - -czf $TARBALL"
else
  git ls-files --recurse-submodules -z |
    grep -zEv '^(trainer|data)/|(^|/)\.env$|(^|/)\.env\.(local|prod|staging)$|answer_key' |
    tar --null -T - -czf "$TARBALL"
  echo "deploy: built $TARBALL ($(wc -c < "$TARBALL") bytes, sha256 $(sha256sum "$TARBALL" | cut -d' ' -f1))"
fi

run aws s3 cp "$TARBALL" "s3://$BUCKET/$KEY" --region "$CT_REGION" --sse AES256

FAILED=0
for instance in $INSTANCES; do
  echo "deploy: installing on $instance"
  ssm_run "$instance" "ct deploy ${SHA:0:12}" \
    "set -euo pipefail" \
    "aws s3 cp s3://$BUCKET/$KEY /tmp/ct-$SHA.tar.gz --region $CT_REGION" \
    "mkdir -p /opt/ct/releases/$SHA" \
    "tar -xzf /tmp/ct-$SHA.tar.gz -C /opt/ct/releases/$SHA" \
    "rm -f /tmp/ct-$SHA.tar.gz" \
    "bash /opt/ct/releases/$SHA/infra/deploy/host_release.sh $SHA" || FAILED=1
done

[ "$DRY_RUN" = 1 ] || rm -f "$TARBALL"
[ "$FAILED" = 0 ] || die "deploy failed on at least one host; see the SSM output above"
echo "deploy: done. Next: infra/deploy/smoke.sh $DEPLOY_ENV"
