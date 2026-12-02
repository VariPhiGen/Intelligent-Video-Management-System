#!/usr/bin/env bash
# setup-runner.sh — make a Linux box a VMS CI runner, in one command.
#
# Everything the E2E workflow needs from the HOST, and nothing it can do for
# itself. Node, npm packages and the Chromium binary are per-job (setup-node,
# `npm ci`, `playwright install`); what is left needs root, so it lives here:
#
#   1. Docker Engine + the compose plugin     (installed if missing)
#   2. curl, git                              (up.sh polls with curl)
#   3. Chromium's system libraries            (`playwright install-deps`, apt)
#   4. the runner user in the `docker` group  (the job runs docker without sudo)
#   5. optionally: download, register and start the Actions runner as a service
#
# Idempotent: re-running on a configured box only fills in what is missing, so
# it is also the fix when the preflight step in e2e.yml goes red.
#
# Usage (as a user with sudo; the runner will run as that user):
#   # host prerequisites only — for a box whose runner is already registered
#   ./scripts/ci/setup-runner.sh
#
#   # prerequisites + register a new runner. Token: repo Settings → Actions →
#   # Runners → New self-hosted runner (it expires after an hour).
#   ./scripts/ci/setup-runner.sh --url https://github.com/VariPhiGen/VMS-onprem \
#       --token <REG_TOKEN> --name roxpc-ci-02 --labels cpu,variphi-ci
#
# ONE RUNNER PER MACHINE. e2e.yml lets different PRs run E2E at the same time
# and relies on each runner being alone on its box: two runners on one machine
# would both start the vms-e2e project on the same ports, and up.sh tears down
# any existing vms-e2e stack first. Do not point --dir at a second directory on
# a box that already has a runner.
#
# Ubuntu/Debian only (apt). Does not touch DeepStream, the GPU driver, or any
# running VMS stack.
set -euo pipefail

# Playwright pinned in e2e/package-lock.json; install-deps for the same version
# installs the libraries that exact Chromium build links against.
PLAYWRIGHT_VERSION="$(sed -n '/"node_modules\/@playwright\/test"/,/version/ s/.*"version": "\(.*\)".*/\1/p' \
  "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/e2e/package-lock.json" 2>/dev/null | head -1)"
PLAYWRIGHT_VERSION="${PLAYWRIGHT_VERSION:-1.63.0}"
NODE_VERSION="22.11.0"

URL="" TOKEN="" NAME="$(hostname)-ci" LABELS="cpu"
RUNNER_DIR="${HOME}/actions-runner"
while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --labels) LABELS="$2"; shift 2 ;;
    --dir) RUNNER_DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,33p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ "$(id -u)" -ne 0 ] || { echo "run as the runner user (with sudo), not as root" >&2; exit 2; }
command -v apt-get >/dev/null || { echo "apt-get not found: Ubuntu/Debian only" >&2; exit 2; }
RUNNER_USER="$(id -un)"
step() { echo "▸ $*"; }

step "base packages (curl, git, ca-certificates)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl git ca-certificates tar >/dev/null

if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
  step "docker + compose already present ($(docker --version))"
else
  step "installing Docker Engine + compose plugin (get.docker.com)"
  curl -fsSL https://get.docker.com | sudo sh
fi

if id -nG "${RUNNER_USER}" | tr ' ' '\n' | grep -qx docker; then
  step "${RUNNER_USER} already in docker group"
else
  step "adding ${RUNNER_USER} to docker group"
  sudo usermod -aG docker "${RUNNER_USER}"
  NEED_RESTART=1
fi

# install-deps needs Node, and the host does not otherwise need one: borrow a
# throwaway Node for this single command instead of installing a system Node
# that would drift from the version setup-node gives the jobs.
step "Chromium system libraries (playwright ${PLAYWRIGHT_VERSION} install-deps)"
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT
ARCH="$(uname -m)"; case "${ARCH}" in x86_64) ARCH=x64 ;; aarch64) ARCH=arm64 ;; esac
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${ARCH}.tar.xz" \
  | tar -xJ -C "${TMP}" --strip-components=1
sudo env "PATH=${TMP}/bin:${PATH}" npm_config_cache="${TMP}/npm" \
  "${TMP}/bin/npx" --yes "playwright@${PLAYWRIGHT_VERSION}" install-deps chromium

if [ -n "${TOKEN}" ]; then
  [ -n "${URL}" ] || { echo "--token needs --url" >&2; exit 2; }
  if [ -f "${RUNNER_DIR}/.runner" ]; then
    step "a runner is already configured in ${RUNNER_DIR}; not re-registering"
  else
    step "downloading the Actions runner into ${RUNNER_DIR}"
    TAG="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
      | sed -n 's/.*"tag_name": *"v\([^"]*\)".*/\1/p' | head -1)"
    mkdir -p "${RUNNER_DIR}"
    curl -fsSL "https://github.com/actions/runner/releases/download/v${TAG}/actions-runner-linux-${ARCH}-${TAG}.tar.gz" \
      | tar -xz -C "${RUNNER_DIR}"
    step "registering ${NAME} with labels: ${LABELS}"
    (cd "${RUNNER_DIR}" && ./config.sh --unattended --replace \
      --url "${URL}" --token "${TOKEN}" --name "${NAME}" --labels "${LABELS}" --work _work)
    (cd "${RUNNER_DIR}" && sudo ./svc.sh install "${RUNNER_USER}" && sudo ./svc.sh start)
    NEED_RESTART=0   # a freshly started service already has the new group
  fi
fi

# A service started before the usermod still runs without the docker group.
if [ "${NEED_RESTART:-0}" = "1" ] && [ -f "${RUNNER_DIR}/svc.sh" ]; then
  step "restarting the runner service so it picks up the docker group"
  (cd "${RUNNER_DIR}" && sudo ./svc.sh stop && sudo ./svc.sh start)
fi

# Host ports are not checked here. The E2E stack publishes only API_PORT,
# KEYCLOAK_PORT and HLS_PUBLIC_PORT (19xxx by default), and e2e/scripts/up.sh
# refuses to start, naming the variable to move, if one is taken.

step "done"
