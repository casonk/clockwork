#!/usr/bin/env bash
# run-job.sh — the upscaler service's renderer in k3s mode: one render, one Job, same arguments and exit
# statuses as `web/upscale.py render-one`. The service's queue loop and ECU lease call it.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
# exec: the lease's stop signal must reach the launcher, which deletes the Job.
exec python3 "$REPO/web/upscale_pod.py" "$@"
