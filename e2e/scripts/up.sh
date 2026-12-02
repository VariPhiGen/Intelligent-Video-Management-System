#!/usr/bin/env bash
# up.sh — bring up the E2E stack and wait until it is genuinely ready.
#
# THREE OVERLAYS, IN ORDER, and the order is the meaning:
#   docker-compose.yml            the product, as it ships
#   docker-compose.bridge.yml     off host networking, onto an isolated bridge
#   e2e/docker-compose.e2e.yml    the simulators, and E2E-only settings
#
# The product file is never edited for testing. Everything the harness needs is
# additive, so a service that behaves differently under E2E is visible as a line
# in one small file rather than a flag buried in the real one.
#
# PROJECT NAME IS THE ISOLATION. `-p vms-e2e` (or E2E_PROJECT) gives this stack
# its own containers, network and volumes. A developer's own stack, or a live
# VMS on the same host, is untouched, and `down.sh -v` cannot reach it. The
# overlay drops the product's fixed `vms_*` container names, so container names
# are <project>-<service>-1 and never collide. Only three host ports are
# published (API_PORT, KEYCLOAK_PORT, HLS_PUBLIC_PORT). All three can be
# overridden from the shell, and they are checked before anything starts.
#
# READINESS IS A CONDITION, NEVER A SLEEP. The script waits for each service to
# answer, with a deadline, and prints what it is waiting for. A fixed sleep here
# would be the first flake in the suite and would teach everyone after us that
# sleeps are how you fix flakes.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
ENV_FILE="${HERE}/../e2e.env"
PROJECT="${E2E_PROJECT:-vms-e2e}"

cd "${ROOT}"

compose() {
  docker compose \
    --project-name "${PROJECT}" \
    --env-file "${ENV_FILE}" \
    -f docker-compose.yml \
    -f docker-compose.bridge.yml \
    -f e2e/docker-compose.e2e.yml \
    "$@"
}

# Resolve a value the way compose does: the shell first, then the env file. The
# script, the stack and the tests (support/env.ts uses the same order) therefore
# cannot disagree about a port.
env_val() {
  local v="${!1:-}"
  if [ -n "${v}" ]; then printf '%s\n' "${v}"; return; fi
  sed -n "s/^${1}=//p" "${ENV_FILE}" | head -1
}

API_PORT="$(env_val API_PORT)"
KEYCLOAK_PORT="$(env_val KEYCLOAK_PORT)"
HLS_PUBLIC_PORT="$(env_val HLS_PUBLIC_PORT)"
# Exported so compose sees the same values when they came from the shell. The
# issuer is the `iss` the browser's token carries, so it must name the Keycloak
# port actually published. Unless the caller pinned it, it follows KEYCLOAK_PORT.
export E2E_PROJECT="${PROJECT}" API_PORT KEYCLOAK_PORT HLS_PUBLIC_PORT

# The stack's network must sit inside 172.16.0.0/12, the range the relay's
# config trusts. See e2e/scripts/pick-subnet.sh for why, and for the failure
# that taught it. A caller can pin one with E2E_SUBNET. Otherwise pick a /24
# no Docker network and no host route already uses. This project's own
# network, if a previous run left one, is removed by the fresh start below, so
# it is not counted as in use.
if [ -z "${E2E_SUBNET:-}" ]; then
  E2E_SUBNET="$(
    {
      for net in $(docker network ls -q); do
        proj="$(docker network inspect -f '{{index .Labels "com.docker.compose.project"}}' "${net}" 2>/dev/null || true)"
        [ "${proj}" = "${PROJECT}" ] && continue
        docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{"\n"}}{{end}}' "${net}" 2>/dev/null || true
      done
      if command -v ip >/dev/null 2>&1; then ip -4 route show 2>/dev/null | awk '{print $1}'; fi
    } | "${HERE}/pick-subnet.sh"
  )" || exit 1
fi
export E2E_SUBNET
export OIDC_ISSUER="${OIDC_ISSUER:-http://localhost:${KEYCLOAK_PORT}/realms/vms}"

echo "▸ project=${PROJECT}  api=:${API_PORT}  keycloak=:${KEYCLOAK_PORT}  hls=:${HLS_PUBLIC_PORT}  subnet=${E2E_SUBNET}"

if [ "${E2E_FRESH:-1}" = "1" ]; then
  echo "▸ removing any previous E2E stack and its volumes"
  # down.sh honours E2E_KEEP_MODELS, so a warm model cache survives a fresh start.
  "${HERE}/down.sh" -v >/dev/null 2>&1 || true
fi

# ── Host ports must be free ────────────────────────────────────────────────
# Checked BEFORE a 20-minute build, and only after this project's own previous
# stack has been removed, so a port held here belongs to someone else: a live
# VMS, another E2E stack, an unrelated service. That process is never stopped.
# The run fails and names the variable to move. A connect() probe through
# bash's /dev/tcp works the same on Linux and macOS and needs no ss/lsof.
port_in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
if [ -z "$(compose ps -q 2>/dev/null)" ]; then
  busy=""
  for var in API_PORT KEYCLOAK_PORT HLS_PUBLIC_PORT; do
    port="${!var}"
    if port_in_use "${port}"; then busy="${busy} ${var}=${port}"; fi
  done
  if [ -n "${busy}" ]; then
    echo "✗ host port(s) already in use:${busy}" >&2
    echo "  Something else on this machine is listening there. It is not ours to stop." >&2
    echo "  Pick free ports from the shell, for example:" >&2
    echo "    API_PORT=29091 KEYCLOAK_PORT=29085 HLS_PUBLIC_PORT=29988 E2E_PROJECT=vms-e2e-b $0" >&2
    exit 1
  fi
fi

# THE PRODUCT IMAGES ARE BUILT TOO, AND LEAVING THEM OUT MADE GREEN MEAN
# NOTHING. `compose up -d` builds an image only when it is MISSING; an image
# left over from a previous run is reused as-is. So the first run on a machine
# tested the working tree and every run after it tested whatever that first run
# had compiled — a change to a service could be exercised by the whole suite and
# never actually run. Found on 2026-09-18, when six new assertions failed
# against an api image built before the code they were written for.
#
# The build is layer-cached, so an unchanged tree costs seconds. E2E_BUILD=0
# skips it for someone iterating on a spec who knows the images are current.
if [ "${E2E_BUILD:-1}" = "1" ]; then
  echo "▸ building images (product + fixtures; E2E_BUILD=0 to skip)"
  compose build
else
  echo "▸ building fixture images only (E2E_BUILD=0)"
  compose build rtsp-cam-1 rtsp-cam-2 onvif-sim webhook-sink
fi

echo "▸ starting the stack"
compose up -d

# ── Readiness ──────────────────────────────────────────────────────────────
# Each gate is the question a test would ask, not a proxy for it.
wait_for() {
  local label="$1" deadline="$2"; shift 2
  local until=$(( SECONDS + deadline ))
  printf '  waiting: %-34s' "${label}"
  while [ "${SECONDS}" -lt "${until}" ]; do
    if "$@" >/dev/null 2>&1; then echo "ok"; return 0; fi
    sleep 1
  done
  echo "TIMEOUT after ${deadline}s"
  echo "--- last 40 lines of the stack log ---" >&2
  compose logs --tail 40 >&2 || true
  return 1
}

http_ok() { curl -fsS --max-time 4 "$1" >/dev/null; }

wait_for "keycloak realm"      180 http_ok "http://localhost:${KEYCLOAK_PORT}/realms/vms/.well-known/openid-configuration"
wait_for "api /health"         180 http_ok "http://localhost:${API_PORT}/health"
wait_for "api serves the SPA"   60 http_ok "http://localhost:${API_PORT}/"
wait_for "auth config is oidc"  60 bash -c \
  "curl -fsS --max-time 4 http://localhost:${API_PORT}/api/auth/config | grep -q '\"mode\":\"oidc\"'"
# Live HLS is only right if the api reports the port that is actually
# published. A mismatch (or an api image built before hls_port existed) would
# leave every live tile empty, with no other symptom until J5.
wait_for "auth config hls_port=${HLS_PUBLIC_PORT}" 60 bash -c \
  "curl -fsS --max-time 4 http://localhost:${API_PORT}/api/auth/config | grep -q '\"hls_port\":${HLS_PUBLIC_PORT}[,}]'"
wait_for "live HLS published"   60 port_in_use "${HLS_PUBLIC_PORT}"

# Containers are addressed as <project>-<service>-1, compose's own naming. The
# overlay removes the product's fixed vms_* names (see its isolation block).
ctr() { printf '%s-%s-1' "${PROJECT}" "$1"; }

wait_for "onvif simulator"      60 \
  docker exec "$(ctr onvif-sim)" python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080').read()"
wait_for "webhook receiver"     60 \
  docker exec "$(ctr webhook-sink)" python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080').read()"
wait_for "mediamtx control api" 120 \
  docker exec "$(ctr onvif-sim)" python3 -c "import urllib.request;urllib.request.urlopen('http://mediamtx:9987/v3/paths/list').read()"

# THE CAMERAS ARE SERVERS, not publishers into the stack's relay. The product's
# MediaMTX holds only paths the api created, so before any camera is onboarded
# it is legitimately empty — waiting for a path there would hang forever. What
# readiness means here is that each camera answers RTSP on its own address,
# which is exactly what the api will later ask MediaMTX to pull from.
for cam in rtsp-cam-1 rtsp-cam-2; do
  wait_for "camera ${cam} serving RTSP" 120 \
    docker exec "$(ctr "${cam}")" sh -c \
      "ffprobe -v error -rtsp_transport tcp -timeout 3000000 \
         -i rtsp://127.0.0.1:8554/e2e-${cam#rtsp-} -show_entries stream=codec_name -of csv=p=0"
  # ${cam#rtsp-} is expanded HERE, by this script. It was escaped until
  # 2026-09-15, which deferred it to the container's shell, where $cam does not
  # exist: every probe asked for the path `e2e-`, the camera answered "path is
  # not configured", and this gate could only ever time out.
done

echo "▸ stack is ready"
echo "     SPA        http://localhost:${API_PORT}/"
echo "     Keycloak   http://localhost:${KEYCLOAK_PORT}/"
echo "     Live HLS   http://localhost:${HLS_PUBLIC_PORT}/"
