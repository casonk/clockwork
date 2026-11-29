#!/usr/bin/env bash
# deploy.sh — run the AI upscaler the way you choose: dev, host or k3s. One entry point, one setting.
#
#   deploy/deploy.sh [--mode dev|host|k3s] up|down|status|verify|mode
#
# The mode comes from, first match wins:
#   1. --mode on the command line
#   2. CLOCKWORK_UPSCALE_DEPLOY_MODE in the environment
#   3. CLOCKWORK_UPSCALE_DEPLOY_MODE in config/deploy.local.env (copy config/deploy.example.env; never committed)
#   4. dev
#
# Only k3s mode touches kubectl, podman or a cluster. See docs/deployment.md.
# -E: the ERR trap used by `k3s up` must also fire for failures inside functions.
set -eEuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
K3S_DIR="${CLOCKWORK_UPSCALE_K3S_DIR:-$HERE/k3s}"
CONFIG_FILE="${CLOCKWORK_UPSCALE_DEPLOY_CONFIG:-$REPO/config/deploy.local.env}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/clockwork-upscale"
MARKER="$STATE_DIR/deploy-mode"
MODES="dev host k3s"
UNIT="clockwork-upscale.service"
NAMESPACE="clockwork-upscale"

usage() {
  sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}

mode="" source_of=""
cmd=""
while [ $# -gt 0 ]; do
  case "$1" in
    --mode) mode="${2:?--mode needs dev, host or k3s}"; source_of="--mode"; shift 2 ;;
    --mode=*) mode="${1#--mode=}"; source_of="--mode"; shift ;;
    -h|--help) usage 0 ;;
    up|down|status|verify|mode) cmd="$1"; shift ;;
    *) echo "unknown argument: $1" >&2; usage 2 ;;
  esac
done
[ -n "$cmd" ] || usage 2

if [ -z "$mode" ] && [ -n "${CLOCKWORK_UPSCALE_DEPLOY_MODE:-}" ]; then mode="$CLOCKWORK_UPSCALE_DEPLOY_MODE"; source_of="environment"; fi
if [ -z "$mode" ] && [ -f "$CONFIG_FILE" ]; then
  # No `|| true`: if reading the config fails, say so rather than quietly choosing dev.
  line="$(python3 -I "$K3S_DIR/env_value.py" "$CONFIG_FILE" CLOCKWORK_UPSCALE_DEPLOY_MODE)"
  if [ -n "$line" ]; then mode="${line#CLOCKWORK_UPSCALE_DEPLOY_MODE=}"; source_of="$CONFIG_FILE"; fi
fi
if [ -z "$mode" ]; then mode="dev"; source_of="default"; fi
case " $MODES " in *" $mode "*) ;; *) echo "unknown deployment mode '$mode' (from $source_of); use one of: $MODES" >&2; exit 2 ;; esac

need() { command -v "$1" >/dev/null 2>&1 || { echo "$2" >&2; exit 1; }; }
marker_is_k3s() { [ -f "$MARKER" ] && [ "$(cat "$MARKER")" = k3s ]; }
set_marker() { mkdir -p "$STATE_DIR"; echo "$1" > "$MARKER"; }
clear_marker() { rm -f "$MARKER"; }
kc() { KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}" "${KUBECTL:-kubectl}" "$@"; }
registry_ready() { curl -fsS --max-time 5 http://10.43.0.50:5000/v2/ >/dev/null 2>&1; }
require_cluster_tools() {
  need "${KUBECTL:-kubectl}" "k3s mode needs kubectl and a running K3s (see docs/deployment.md). dev and host modes need neither."
  need podman "k3s mode needs podman, to build the image"
  export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
  registry_ready || {
    echo "k3s mode needs the in-cluster registry: run install-registry.sh and enable-registry-mirror.sh from crew-chief's deploy/k3s" >&2
    exit 1
  }
}

VENV_PYTHON="${CLOCKWORK_UPSCALE_PYTHON:-$HOME/.local/share/clockwork/upscale-venv/bin/python}"
unit_installed() { systemctl --user cat "$UNIT" >/dev/null 2>&1; }
require_unit() {
  unit_installed || {
    echo "$UNIT is not installed. Install it with Clockwork from examples/clockwork/upscale.toml (see docs/deployment.md)" >&2
    exit 1
  }
}
show_unit() {
  printf '%-34s %-9s %s\n' "$UNIT" "$(systemctl --user is-active "$UNIT" 2>/dev/null || true)" \
    "$(systemctl --user is-enabled "$UNIT" 2>/dev/null || true)"
}

case "$cmd:$mode" in
  mode:*) echo "$mode (from $source_of)" ;;

  # ---- dev: render one video in the foreground, no systemd, no cluster ----
  up:dev) exec "$VENV_PYTHON" "$REPO/web/upscale.py" run --once ;;
  down:dev) echo "dev mode runs once in the foreground; there is nothing to stop" ;;
  status:dev|verify:dev) exec python3 "$REPO/web/upscale.py" queue ;;

  # ---- host: the systemd user service renders in its own venv ----
  up:host)
    if marker_is_k3s; then
      echo "the K3s renderer is active; switching the service back to render on the host"
      if command -v "${KUBECTL:-kubectl}" >/dev/null 2>&1; then "$K3S_DIR/handover.sh" pod-off
      else echo "kubectl is not installed: remove the unit's k3s drop-in yourself (docs/deployment.md) or renders still go to a pod" >&2; exit 1; fi
    fi
    require_unit
    systemctl --user enable --now "$UNIT"
    clear_marker
    ;;
  down:host) systemctl --user disable --now "$UNIT"; clear_marker ;;
  status:host) show_unit ;;
  verify:host) systemctl --user is-active --quiet "$UNIT" && echo "$UNIT is active" ;;

  # ---- k3s: the same service runs the queue and the ECU lease; each render runs in a pod ----
  # The queue loop, the lease, the pause files and the web start/stop buttons all stay on the unit. Only a
  # drop-in changes: it names run-job.sh as the renderer, so a failed step leaves renders on the host.
  up:k3s)
    require_cluster_tools
    require_unit
    "$K3S_DIR/prepare-host.sh"
    "$K3S_DIR/build-image.sh"
    "$K3S_DIR/apply.sh"
    "$K3S_DIR/verify.sh"
    # Point the service at the pod only after verify passed: until then it renders on the host as before.
    "$K3S_DIR/handover.sh" pod-on
    systemctl --user enable --now "$UNIT"
    set_marker k3s
    ;;
  down:k3s) "$0" --mode host up; echo "rolled back: renders run on the host again; the namespace is left in place (kubectl delete ns $NAMESPACE removes it)" ;;
  status:k3s) show_unit; kc -n "$NAMESPACE" get jobs,pods 2>&1 || true ;;
  verify:k3s) "$K3S_DIR/verify.sh" ;;
esac
