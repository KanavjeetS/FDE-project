#!/usr/bin/env bash
# Build ct-erpnext:<ERP_TAG>: ERPNext from apps.json on the pinned frappe_docker layered
# image, then ct_hooks layered on top. Usage: erpnext/build.sh   (or: make build-erpnext)
#
# Needs Docker with BuildKit, and the submodule initialised:
#   git submodule update --init --recursive
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
FD="$HERE/frappe_docker"
ERP_TAG="${ERP_TAG:-v16.61.0}"
BASE_TAG="ct-erpnext-base:${ERP_TAG}"
IMAGE_TAG="ct-erpnext:${ERP_TAG}"
export DOCKER_BUILDKIT=1

if [ ! -f "$FD/images/layered/Containerfile" ]; then
  echo "frappe_docker submodule is empty: run 'git submodule update --init --recursive'" >&2
  exit 1
fi

echo "==> [1/2] ERPNext layered image ($BASE_TAG)"
# apps.json is a BuildKit secret: never pass it as --build-arg (it would show in image history).
# CACHE_BUST changes with the ERPNext tag so the app step does not reuse an old cache.
docker build \
  --build-arg FRAPPE_BRANCH=version-16 \
  --build-arg CACHE_BUST="$ERP_TAG" \
  --secret id=apps_json,src="$HERE/apps.json" \
  --tag "$BASE_TAG" \
  --file "$FD/images/layered/Containerfile" \
  "$FD"

echo "==> [2/2] ct_hooks layer ($IMAGE_TAG)"
docker build \
  --build-arg BASE_IMAGE="$BASE_TAG" \
  --tag "$IMAGE_TAG" \
  --file "$HERE/Containerfile" \
  "$HERE"

echo "==> built $IMAGE_TAG"
docker run --rm --entrypoint bash "$IMAGE_TAG" -c 'cat /home/frappe/frappe-bench/sites/apps.txt'
