#!/usr/bin/env bash
# apply.sh — create the namespace, then the network policy, then the volumes. Render Jobs are created one at a
# time by web/upscale_pod.py. Machine-specific values (paths, node) are rendered here and never committed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
KUBECTL="${KUBECTL:-kubectl}"

node="$("$KUBECTL" get nodes -o jsonpath='{.items[0].metadata.name}')"
[ -n "$node" ] || { echo "no node found" >&2; exit 1; }
volumes="$(python3 "$REPO/web/upscale_pod.py" volumes "$node")"

"$KUBECTL" apply -f "$HERE/manifests/00-namespace.yaml"
"$KUBECTL" apply -f "$HERE/manifests/30-network-policy.yaml"
"$KUBECTL" apply -f - <<<"$volumes"
