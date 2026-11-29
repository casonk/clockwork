#!/usr/bin/env bash
# handover.sh pod-on|pod-off — make the upscaler service render in K3s, or on the host again. No sudo.
# pod-on installs a systemd drop-in that names run-job.sh as the renderer and restarts the service if it is
# running (the render in progress resumes from its saved chunks). pod-off removes it and deletes any render Job.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
UNIT=clockwork-upscale.service
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$UNIT.d"
DROPIN="$UNIT_DIR/zz-k3s-run.conf"
case "${1:-}" in
  pod-on)
    kubectl_bin="$(command -v "${KUBECTL:-kubectl}")"
    mkdir -p "$UNIT_DIR"
    sed -e "s#__REPO__#$REPO#g" -e "s#__KUBECTL__#$kubectl_bin#g" "$HERE/systemd/zz-k3s-run.conf" >"$DROPIN"
    systemctl --user daemon-reload
    # A later drop-in could set the renderer again. Check the unit really got it, and undo if it did not.
    if ! systemctl --user show "$UNIT" -p Environment --value 2>/dev/null | grep -q "deploy/k3s/run-job.sh"; then
      rm -f "$DROPIN"
      systemctl --user daemon-reload
      echo "$UNIT did not pick up the renderer from $DROPIN (another drop-in overrides it?). Removed it; see docs/deployment.md" >&2
      exit 1
    fi
    systemctl --user try-restart "$UNIT"
    ;;
  pod-off)
    rm -f "$DROPIN"
    systemctl --user daemon-reload
    # Restart first: stopping the launcher deletes its Job. Then remove anything a killed launcher left.
    systemctl --user try-restart "$UNIT"
    KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}" "${KUBECTL:-kubectl}" -n clockwork-upscale \
      delete job -l app=clockwork-upscale --ignore-not-found --cascade=foreground --timeout=60s
    ;;
  *) echo "usage: $0 pod-on|pod-off"; exit 2 ;;
esac
