#!/usr/bin/env bash
# enable-gpu-runtime.sh — let K3s pods use the NVIDIA GPU. Run once, as root (it never elevates itself).
#
#   1. adds NVIDIA's package repository and installs nvidia-container-toolkit (host updates keep it current)
#   2. turns on the SELinux boolean container_use_devices, so a container can open the devices it is given
#      (this applies to every container; a pod still only gets devices the runtime hands it)
#   3. restarts K3s, which detects the runtime at start-up; running containers keep running
#
# Undo: setsebool -P container_use_devices off; dnf remove nvidia-container-toolkit; restart k3s.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run this as root" >&2; exit 1; }
REPO_URL="https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo"
REPO_FILE=/etc/yum.repos.d/nvidia-container-toolkit.repo
CONTAINERD_CONFIG=/var/lib/rancher/k3s/agent/etc/containerd/config.toml

command -v nvidia-smi >/dev/null || { echo "no NVIDIA driver on this machine" >&2; exit 1; }
tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
curl --proto '=https' --tlsv1.2 -fsSL "$REPO_URL" -o "$tmp"
grep -q '^\[nvidia-container-toolkit\]' "$tmp" || { echo "unexpected content from $REPO_URL" >&2; exit 1; }
install -m 0644 "$tmp" "$REPO_FILE"
dnf install -y nvidia-container-toolkit
setsebool -P container_use_devices on
systemctl restart k3s
for _ in $(seq 1 60); do
  if grep -q 'nvidia-container-runtime' "$CONTAINERD_CONFIG" 2>/dev/null; then
    echo "K3s now has the nvidia runtime. Next, as your user: deploy/deploy.sh --mode k3s up"
    exit 0
  fi
  sleep 2
done
echo "K3s restarted but $CONTAINERD_CONFIG does not mention the nvidia runtime; check: journalctl -u k3s" >&2
exit 1
