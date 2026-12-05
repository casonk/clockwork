#!/usr/bin/env bash
# verify.sh — prove the cluster side is in place, confined, and able to render. Exit 0 only if every check passed;
# exit 2 when nothing could be verified.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
KUBECTL="${KUBECTL:-kubectl}"
NS=clockwork-upscale

"$KUBECTL" get ns "$NS" >/dev/null 2>&1 || { echo "no namespace $NS: nothing was verified" >&2; exit 2; }
fail=0
check() { # check DESCRIPTION EXPECTED ACTUAL
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (expected '$2', got '$3')"; fail=1; fi
}
check "namespace enforces the restricted pod security level" restricted \
  "$("$KUBECTL" get ns "$NS" -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}' 2>/dev/null || true)"
check "the no-network policy is present" clockwork-upscale-no-network \
  "$("$KUBECTL" -n "$NS" get ciliumnetworkpolicy clockwork-upscale-no-network -o jsonpath='{.metadata.name}' 2>/dev/null || true)"
eval "$(python3 -I "$HERE/folders.py" "$HERE/../..")"
wanted="Bound Bound Bound Bound"
[ -z "$OVERFLOW" ] || wanted="$wanted Bound"
check "all the volumes are bound" "$wanted" \
  "$("$KUBECTL" -n "$NS" get pvc -o jsonpath='{.items[*].status.phase}' 2>/dev/null || true)"
[ "$fail" -eq 0 ] || exit 1
"$HERE/verify-image.sh"
