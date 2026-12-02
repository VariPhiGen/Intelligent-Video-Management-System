#!/usr/bin/env bash
# down.sh — remove the E2E stack. `-v` also removes its volumes.
#
# Volumes are project-scoped, so this cannot reach a developer's own stack even
# with -v. That is the whole reason the project name is pinned.
#
# E2E_KEEP_MODELS=1 makes -v spare the search_models volume. Everything that is
# state (databases, recordings, MinIO) still goes; only downloaded weights stay,
# so a self-hosted runner does not re-pull CLIP and the plate models every run.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
PROJECT="${E2E_PROJECT:-vms-e2e}"
cd "${ROOT}"

ARGS=()
WIPE_VOLUMES=0
for a in "$@"; do
  if [ "${a}" = "-v" ] && [ "${E2E_KEEP_MODELS:-0}" = "1" ]; then
    WIPE_VOLUMES=1
  else
    ARGS+=("${a}")
  fi
done

docker compose \
  --project-name "${PROJECT}" \
  --env-file "${HERE}/../e2e.env" \
  -f docker-compose.yml -f docker-compose.bridge.yml -f e2e/docker-compose.e2e.yml \
  down --remove-orphans ${ARGS[@]+"${ARGS[@]}"}

if [ "${WIPE_VOLUMES}" = "1" ]; then
  docker volume ls -q --filter "label=com.docker.compose.project=${PROJECT}" \
    | grep -vx "${PROJECT}_search_models" \
    | xargs -r docker volume rm >/dev/null
fi
