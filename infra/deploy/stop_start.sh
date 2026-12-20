#!/usr/bin/env bash
# Stop or start the staging instances (a stopped stack pays no compute or public IPv4; EBS is kept).
# usage: infra/deploy/stop_start.sh stop|start [staging] [--dry-run]
# Env:   CT_INSTANCE_IDS (else terraform output), CT_REGION
set -euo pipefail
# shellcheck source=infra/deploy/_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"
parse_common_args "$@"
[ "${#REST_ARGS[@]}" -eq 1 ] || die "usage: stop_start.sh stop|start [staging] [--dry-run]"
ACTION="${REST_ARGS[0]}"
INSTANCES="$(resolve_instances)"
read -r -a IDS <<< "$INSTANCES"

case "$ACTION" in
  stop)
    run aws ec2 stop-instances --region "$CT_REGION" --instance-ids "${IDS[@]}"
    run aws ec2 wait instance-stopped --region "$CT_REGION" --instance-ids "${IDS[@]}"
    echo "stop_start: stopped. Compute and IPv4 billing end; EBS volumes still bill."
    ;;
  start)
    run aws ec2 start-instances --region "$CT_REGION" --instance-ids "${IDS[@]}"
    run aws ec2 wait instance-status-ok --region "$CT_REGION" --instance-ids "${IDS[@]}"
    echo "stop_start: started. Containers restart on boot (restart policies); then run infra/deploy/smoke.sh $DEPLOY_ENV"
    ;;
  *) die "action must be stop or start, got: $ACTION" ;;
esac
