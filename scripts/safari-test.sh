#!/usr/bin/env bash
# Run the library player tests in Safari. See docs/safari-testing.md.
#   safari-test.sh [webkit|safari|ios-simulator] [pytest arguments]
# webkit (default) starts a throwaway container unless CLOCKWORK_WEBKIT_WS names a server.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

target="${1:-webkit}"
[[ $# -gt 0 ]] && shift
case "${target}" in
  webkit | safari | ios-simulator) ;;
  *)
    echo "usage: $0 [webkit|safari|ios-simulator] [pytest arguments]" >&2
    exit 2
    ;;
esac

python_bin="${PYTHON:-python3}"
export CLOCKWORK_SAFARI_TARGET="${target}"
export CLOCKWORK_SAFARI_SHOTS="${CLOCKWORK_SAFARI_SHOTS:-${PWD}/safari-shots}"
mkdir -p "${CLOCKWORK_SAFARI_SHOTS}"

if [[ "${target}" == webkit && -z "${CLOCKWORK_WEBKIT_WS:-}" ]]; then
  engine="${CONTAINER_ENGINE:-podman}"
  command -v "${engine}" >/dev/null || { echo "${engine} is not installed" >&2; exit 1; }
  version="$("${python_bin}" -c 'from importlib.metadata import version; print(version("playwright"))')"
  image="localhost/clockwork-webkit:v${version}"
  name="clockwork-webkit-$$"
  port="${CLOCKWORK_WEBKIT_PORT:-3011}"
  if ! "${engine}" image exists "${image}"; then
    "${engine}" build --build-arg "PLAYWRIGHT_VERSION=${version}" -t "${image}" \
      -f tests/safari/Containerfile tests/safari
  fi
  # Host networking so the browser reaches the test app on this machine's loopback.
  "${engine}" run -d --rm --init --ipc=host --network=host --name "${name}" \
    -e "PORT=${port}" "${image}" >/dev/null
  trap '"${engine}" stop -t 2 "${name}" >/dev/null 2>&1 || true' EXIT
  ready=0
  for _ in $(seq 1 120); do
    if "${engine}" logs "${name}" 2>&1 | grep -q "Listening on"; then
      ready=1
      break
    fi
    sleep 0.5
  done
  [[ "${ready}" == 1 ]] || { echo "the WebKit server did not start on port ${port}" >&2; exit 1; }
  export CLOCKWORK_WEBKIT_WS="ws://127.0.0.1:${port}/"
fi

"${python_bin}" -m pytest -v tests/test_library_player_safari.py "$@"
