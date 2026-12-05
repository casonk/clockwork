#!/usr/bin/env bash
# prepare-host.sh — check the GPU runtime and the arbiter setting, and label the folders the pod mounts. No sudo.
#
# The only change it makes: the clockwork cache folder (and the overflow folder, if set) gets the library's SELinux label so the pod can use it
# (undo: restorecon -RF ~/.cache/clockwork). The library itself is checked, never relabelled.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
KUBECTL="${KUBECTL:-kubectl}"
bad=0

gpu_help="run it yourself: sudo $HERE/enable-gpu-runtime.sh"
command -v nvidia-container-runtime >/dev/null 2>&1 || { echo "the NVIDIA container runtime is not installed; $gpu_help" >&2; bad=1; }
"$KUBECTL" get runtimeclass nvidia >/dev/null 2>&1 || { echo "K3s has no 'nvidia' RuntimeClass; $gpu_help" >&2; bad=1; }
if command -v getsebool >/dev/null 2>&1 && ! getsebool container_use_devices 2>/dev/null | grep -q ' on$'; then
  echo "SELinux blocks containers from the GPU (container_use_devices is off); $gpu_help" >&2
  bad=1
fi

# The arbiter attributes GPU processes by name; its setting must match the process inside the pod too.
ecu_configs=("$HOME"/.config/*ecu*/config.toml)
[ -z "${CLOCKWORK_ECU_CONFIG:-}" ] || ecu_configs=("$CLOCKWORK_ECU_CONFIG")
for ecu_config in "${ecu_configs[@]}"; do
  if [ -f "$ecu_config" ]; then
    python3 -I "$HERE/check_ecu_config.py" "$ecu_config" || bad=1
  fi
done
[ "$bad" -eq 0 ] || exit 1

eval "$(python3 -I "$HERE/folders.py" "$REPO")"
[ -d "$LIBRARY" ] || { echo "missing: $LIBRARY (is the volume mounted?)" >&2; exit 1; }
mkdir -p "$OUTPUT" "$CACHE" "$WORK" "$MODELS"
[ -f "$MODELS/realesr-general-x4v3.pth" ] || { echo "model weights are missing from $MODELS (see the README)" >&2; exit 1; }
# Never created here: with its disk unmounted that would fill the disk underneath.
[ -z "$OVERFLOW" ] || [ -d "$OVERFLOW" ] || { echo "missing overflow folder: $OVERFLOW (mount its disk, then mkdir it)" >&2; exit 1; }
if command -v chcon >/dev/null 2>&1; then
  level="$(stat -c %C "$LIBRARY" | cut -d: -f4-)"
  case "$(stat -c %C "$LIBRARY")" in
    *:container_file_t:*)
      chcon -R -t container_file_t -l "$level" "$CACHE"
      [ -z "$OVERFLOW" ] || chcon -R -t container_file_t -l "$level" "$OVERFLOW"
      ;;
  esac
fi
python3 "$REPO/web/upscale_pod.py" check-folders
