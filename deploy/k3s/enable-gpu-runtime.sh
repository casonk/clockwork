#!/usr/bin/env bash
# enable-gpu-runtime.sh [--repo-only] — let K3s pods use the NVIDIA GPU. Run as root (it never elevates itself).
#
#   1. adds NVIDIA's package repository with package signature checks on, and trusts NVIDIA's key only if it has
#      the fingerprint below (NVIDIA's repo file ships with gpgcheck=0, although its packages are signed)
#   2. installs nvidia-container-toolkit (host updates keep it current)
#   3. turns on the SELinux boolean container_use_devices, so a container can open the devices it is given
#      (this applies to every container; a pod still only gets devices the runtime hands it)
#   4. restarts K3s, which detects the runtime at start-up; running containers keep running
#
# --repo-only does step 1 alone: no install, no SELinux change, no restart.
#
# Undo: setsebool -P container_use_devices off; dnf remove nvidia-container-toolkit; restart k3s.
set -euo pipefail
case "${1:-}" in
  "") repo_only="" ;;
  --repo-only) repo_only=1 ;;
  *) echo "usage: $0 [--repo-only]" >&2; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || { echo "run this as root" >&2; exit 1; }
REPO_URL="https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo"
REPO_FILE=/etc/yum.repos.d/nvidia-container-toolkit.repo
KEY_URL="https://nvidia.github.io/libnvidia-container/gpgkey"
KEY_FINGERPRINT=C95B321B61E88C1809C4F759DDCAE044F796ECB0 # public key fingerprint, not a secret: gitleaks:allow
CONTAINERD_CONFIG=/var/lib/rancher/k3s/agent/etc/containerd/config.toml

[ -n "$repo_only" ] || command -v nvidia-smi >/dev/null || { echo "no NVIDIA driver on this machine" >&2; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fetch() { curl --proto '=https' --tlsv1.2 -fsSL "$1" -o "$2"; }

fetch "$REPO_URL" "$tmp/repo"
grep -q '^\[nvidia-container-toolkit\]' "$tmp/repo" || { echo "unexpected content from $REPO_URL" >&2; exit 1; }
sed -i 's/^gpgcheck[[:space:]]*=.*/gpgcheck=1/' "$tmp/repo"
[ "$(grep -c '^\[' "$tmp/repo")" = "$(grep -cx 'gpgcheck=1' "$tmp/repo")" ] || {
  echo "could not turn on signature checks for every section of $REPO_URL; nothing was changed" >&2
  exit 1
}

fetch "$KEY_URL" "$tmp/key"
mkdir -m 700 "$tmp/gnupg"
# The fingerprint of every primary key in the file. Anything but exactly the expected one is refused.
found="$(gpg --homedir "$tmp/gnupg" --batch --quiet --show-keys --with-colons "$tmp/key" |
  awk -F: '$1 == "pub" { primary = 1 } $1 == "fpr" && primary { print $10; primary = 0 }')"
[ "$found" = "$KEY_FINGERPRINT" ] || {
  echo "unexpected signing key from $KEY_URL (fingerprint '${found:-none}'); nothing was changed" >&2
  exit 1
}

rpm --import "$tmp/key"
install -m 0644 "$tmp/repo" "$REPO_FILE"
if [ -n "$repo_only" ]; then
  echo "NVIDIA packages are now signature-checked ($REPO_FILE)"
  exit 0
fi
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
