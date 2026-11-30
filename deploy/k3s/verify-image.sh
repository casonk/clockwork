#!/usr/bin/env bash
# verify-image.sh [IMAGE] — render a generated clip in a pod from IMAGE (default: the live tag), end to end:
# GPU, model weights, NVENC and both temperature sensors. traction-control's image refresh runs this on a
# candidate before promoting it. Takes a GPU lease when the ECU is installed, which pauses the upscaler.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
IMAGE="${1:-localhost:5000/clockwork-upscale:k3s}"
command=(python3 "$REPO/web/upscale_pod.py" selftest --image "$IMAGE")
if command -v "${ECU:-ecu}" >/dev/null 2>&1; then
  exec "${ECU:-ecu}" run --gpu quiet --priority batch --wait --max-wait 6h -- "${command[@]}"
fi
exec "${command[@]}"
