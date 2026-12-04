#!/usr/bin/env bash
# verify.sh — one entry point for checking a change, for humans and agents alike.
#
# Runs the same commands CI runs (.github/workflows/tests.yml), so a green run
# here predicts a green run there. It doesn't duplicate any test logic: every
# mode below wraps an existing command.
#
#   scripts/verify.sh                 quick: choose checks from what changed vs BASE
#   scripts/verify.sh --list          print what quick mode would run; run nothing
#   scripts/verify.sh service <name>  pytest for one service (repeatable: service a b)
#   scripts/verify.sh frontend        vitest + tsc typecheck
#   scripts/verify.sh static          repo-level topology tests + test-ledger and config-reference checks
#   scripts/verify.sh lint            ruff (Python) + shellcheck (shell scripts);
#                                     needs tests/requirements-lint.txt installed
#   scripts/verify.sh db [file ...]   the PostgreSQL suites (*_db.py), each on its
#                                     own fresh scratch database
#   scripts/verify.sh all             every hermetic suite, db included (no E2E)
#   scripts/verify.sh e2e [spec ...]  isolated E2E stack + Playwright; logs kept
#   scripts/verify.sh e2e-plan        print the journeys this change needs, vs
#                                     BASE: "all", "none" or spec names. The
#                                     e2e workflow runs exactly these on a PR.
#
# Environment:
#   BASE=production    branch to diff against in quick mode
#   PYTHON=python3     interpreter used for pytest
#   PG_TEST_ADMIN_URL=postgresql://user:pw@host:5432/postgres
#                      a Postgres server db mode may create and drop scratch
#                      databases on (CI's service container). Unset: db mode
#                      starts a throwaway postgres:15-alpine container on a
#                      random loopback port and removes it afterwards. Never
#                      point this at a server holding real data.
#   STRICT=1           a SKIP fails the run too. CI sets it: there, a suite
#                      that ran nothing is a broken job, not a pass.
#   E2E_KEEP=1         leave the E2E stack running after the run (default: tear down)
#   E2E_BUILD=0        passed through to up.sh; skip product image rebuilds
#   E2E_PROJECT, API_PORT, KEYCLOAK_PORT, HLS_PUBLIC_PORT
#                      run against a second E2E stack on the same host (see
#                      e2e/README.md, Isolation); passed through unchanged
#   E2E_SUBNET         force the E2E network's /24 (default: up.sh picks a free
#                      one inside 172.16.0.0/12, which the relay trusts)
#   APT_MIRROR=http://mirrors.edge.kernel.org/debian
#                      faster Debian mirror for image builds on a slow host
#
# Exit status is non-zero if any check failed. The summary at the end lists
# every check as PASS, FAIL or SKIP. A SKIP is reported, never hidden.
#
# PASS MEANS TESTS RAN. A pytest run that exits 0 with nothing passed — every
# test skipped, which is what a *_db.py suite does without its database — is
# recorded as SKIP, not PASS. A PASS line carries its own "N passed, M skipped"
# so a partly skipped suite is visible too.
#
# SAFETY: this script never touches a stack other than the E2E project
# (vms-e2e), and it never reads the repository's .env.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}" || exit 1

BASE="${BASE:-production}"
PYTHON="${PYTHON:-python3}"

# Services whose requirements are pinned are tested with their real deps in CI;
# the ML ones use tests/requirements-test.txt (lean) and expect some skips.
PINNED_SERVICES="camera-mgmt nvr mqtt-modbus"
LEAN_SERVICES="analytics frames motion smartsearch"

RESULTS=()   # "STATUS|name|detail"
FAILED=0

record() {
  RESULTS+=("$1|$2|${3:-}")
  [ "$1" = "FAIL" ] && FAILED=1
  [ "$1" = "SKIP" ] && [ "${STRICT:-0}" = "1" ] && FAILED=1
  return 0
}

run_check() {
  # run_check <name> <cmd...>   runs the command, records PASS/FAIL, and echoes the command
  local name="$1"; shift
  echo
  echo "━━ ${name}"
  echo "   \$ $*"
  if "$@"; then record PASS "${name}" "$*"; else record FAIL "${name}" "$*"; fi
}

run_pytest_check() {
  # run_pytest_check <name> <cmd...>   like run_check, but reads pytest's own
  # summary: exit 0 with nothing passed is a SKIP, and PASS says what ran.
  local name="$1"; shift
  local out status summary passed skipped reason
  out="$(mktemp)"
  echo
  echo "━━ ${name}"
  echo "   \$ $*"
  "$@" 2>&1 | tee "${out}"
  status="${PIPESTATUS[0]}"
  summary="$(grep -E '[0-9]+ (passed|failed|skipped|errors?)' "${out}" | tail -1)"
  passed="$(grep -oE '[0-9]+ passed' <<<"${summary}" | grep -oE '[0-9]+' || true)"
  skipped="$(grep -oE '[0-9]+ skipped' <<<"${summary}" | grep -oE '[0-9]+' || true)"
  if [ "${status}" != 0 ]; then
    record FAIL "${name}" "$* (exit ${status})"
  elif [ "${passed:-0}" = 0 ]; then
    reason="$(grep -m1 -E '^SKIPPED' "${out}" | sed 's/^SKIPPED \[[0-9]*\] //')"
    record SKIP "${name}" "nothing ran: ${skipped:-0} skipped${reason:+ — ${reason}}"
  else
    record PASS "${name}" "${passed} passed${skipped:+, ${skipped} skipped}"
  fi
  rm -f "${out}"
}

last_passed() { [ "${#RESULTS[@]}" -gt 0 ] && [ "${RESULTS[${#RESULTS[@]}-1]%%|*}" = "PASS" ]; }

have() { command -v "$1" >/dev/null 2>&1; }

# ── Individual checks ───────────────────────────────────────────────────────

check_service() {
  local svc="$1"
  if [ ! -d "services/${svc}/tests" ]; then
    record FAIL "service ${svc}" "no services/${svc}/tests directory"
    return
  fi
  if ! "${PYTHON}" -c "import pytest" >/dev/null 2>&1; then
    record FAIL "service ${svc}" "pytest not installed for ${PYTHON} (pip install -r tests/requirements-test.txt)"
    return
  fi
  local extra=()
  case " ${LEAN_SERVICES} " in *" ${svc} "*) extra=(-rs) ;; esac
  run_pytest_check "service ${svc}" "${PYTHON}" -m pytest "services/${svc}/tests" -q ${extra[@]+"${extra[@]}"}
}

db_suites() {
  # The *_db.py files of one service, or of every service.
  local svc="${1:-*}"
  ls services/${svc}/tests/*_db.py 2>/dev/null || true
}

pg_admin() {
  # pg_admin <sql> — one statement on the admin database, through asyncpg
  # (already required by the suites), so no psql is needed on the host.
  "${PYTHON}" - "${DB_ADMIN_URL}" "$1" <<'PY'
import asyncio, sys
import asyncpg

async def main(url, sql):
    conn = await asyncpg.connect(url)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()

asyncio.run(main(sys.argv[1], sys.argv[2]))
PY
}

check_db() {
  # check_db [file ...]   each *_db.py suite on its own empty database.
  #
  # Every suite refuses a database that already has tables, because each one
  # migrates from empty (some to a fixed revision). So every file gets a fresh
  # database, created and dropped here, and its *_TEST_DB variables — read from
  # the file itself — all point at it.
  local files=("$@")
  if [ "${#files[@]}" -eq 0 ]; then
    # shellcheck disable=SC2207
    files=($(db_suites))
  fi
  if [ "${#files[@]}" -eq 0 ]; then
    record SKIP "db" "no *_db.py suites found"
    return
  fi
  if ! "${PYTHON}" -c "import pytest, asyncpg, alembic" >/dev/null 2>&1; then
    record FAIL "db" "needs pytest, asyncpg and alembic for ${PYTHON} (pip install -r services/camera-mgmt/requirements.txt pytest pytest-asyncio)"
    return
  fi

  local container=""
  DB_ADMIN_URL="${PG_TEST_ADMIN_URL:-}"
  if [ -z "${DB_ADMIN_URL}" ]; then
    if ! have docker; then
      record FAIL "db" "docker not available (or set PG_TEST_ADMIN_URL)"
      return
    fi
    container="verify-pg-$$"
    echo
    echo "━━ db: starting throwaway postgres:15-alpine (${container})"
    if ! docker run -d --rm --name "${container}" -e POSTGRES_USER=verify \
         -e POSTGRES_PASSWORD=verify -e POSTGRES_DB=verify \
         -p 127.0.0.1::5432 postgres:15-alpine >/dev/null; then
      record FAIL "db" "could not start a postgres container"
      return
    fi
    local port=""
    for _ in $(seq 1 60); do
      docker exec "${container}" pg_isready -U verify -q >/dev/null 2>&1 && break
      sleep 1
    done
    port="$(docker port "${container}" 5432/tcp 2>/dev/null | head -1 | sed 's/.*://')"
    if [ -z "${port}" ] || ! docker exec "${container}" pg_isready -U verify -q >/dev/null 2>&1; then
      record FAIL "db" "postgres container did not become ready"
      docker rm -f "${container}" >/dev/null 2>&1 || true
      return
    fi
    DB_ADMIN_URL="postgresql://verify:verify@127.0.0.1:${port}/verify"
  fi

  local f name db url vars envs v
  for f in "${files[@]}"; do
    name="$(basename "${f}" .py)"
    db="verify_${name}_$$"
    if ! pg_admin "CREATE DATABASE ${db}" >/dev/null 2>&1; then
      record FAIL "db ${name}" "could not create scratch database ${db}"
      continue
    fi
    url="${DB_ADMIN_URL%/*}/${db}"
    url="postgresql+asyncpg://${url#*://}"
    vars="$(grep -oE '\b[A-Z_]+_TEST_DB\b' "${f}" | sort -u)"
    envs=()
    for v in ${vars}; do envs+=("${v}=${url}"); done
    run_pytest_check "db ${name}" env ${envs[@]+"${envs[@]}"} \
      "${PYTHON}" -m pytest "${f}" -q -rs -p no:cacheprovider
    pg_admin "DROP DATABASE IF EXISTS ${db} WITH (FORCE)" >/dev/null 2>&1 || true
  done

  if [ -n "${container}" ]; then
    docker rm -f "${container}" >/dev/null 2>&1 || true
  fi
}

check_frontend() {
  if ! have npm; then record FAIL "frontend" "npm not installed"; return; fi
  if [ ! -d frontend-react/node_modules ]; then
    run_check "frontend install" npm --prefix frontend-react ci
    last_passed || return
  fi
  run_check "frontend tests"     npm --prefix frontend-react run test
  run_check "frontend typecheck" npm --prefix frontend-react run typecheck
}

check_static() {
  if "${PYTHON}" -c "import pytest, yaml" >/dev/null 2>&1; then
    run_check "repo topology tests" "${PYTHON}" -m pytest tests -q -rs
  else
    record FAIL "repo topology tests" "needs pytest + pyyaml for ${PYTHON}"
  fi
  run_check "test ledger" "${PYTHON}" scripts/coverage_ledger.py --check
  run_check "config reference" "${PYTHON}" scripts/config_reference.py --check
}

check_lint() {
  # Both linters are pinned in tests/requirements-lint.txt and configured in
  # the tree (ruff.toml; shellcheck directives beside the lines they excuse),
  # so this runs the same rules here and in CI. A linter that is not installed
  # is a FAIL, like a missing pytest: a lint check that quietly did nothing
  # reads as a clean tree.
  local hint="pip install -r tests/requirements-lint.txt"
  if "${PYTHON}" -m ruff --version >/dev/null 2>&1; then
    run_check "python lint" "${PYTHON}" -m ruff check .
  else
    record FAIL "python lint" "ruff not installed for ${PYTHON} (${hint})"
  fi

  # The shellcheck-py wheel puts the binary beside the interpreter it was
  # installed for, which is not on PATH unless that environment is activated.
  # (This comment must not START with the tool's name: a comment that does is
  # read as a directive, and the linter then fails on its own runner.)
  local sc=""
  if have shellcheck; then
    sc="shellcheck"
  elif have "${PYTHON}" && [ -x "$(dirname "$(command -v "${PYTHON}")")/shellcheck" ]; then
    sc="$(dirname "$(command -v "${PYTHON}")")/shellcheck"
  fi
  if [ -z "${sc}" ]; then
    record FAIL "shell lint" "shellcheck not installed (${hint})"
    return
  fi
  # Tracked scripts only: *.sh, plus `vms`, the one shell entry point without
  # the suffix. -S warning leaves out the style and info notes.
  local scripts=() f
  while IFS= read -r f; do scripts+=("${f}"); done < <(git ls-files -- '*.sh' vms)
  if [ "${#scripts[@]}" -eq 0 ]; then
    record SKIP "shell lint" "no tracked shell scripts"
    return
  fi
  run_check "shell lint" "${sc}" -S warning "${scripts[@]}"
}

check_e2e() {
  # Runs against the isolated vms-e2e project only. Collects logs whatever the
  # outcome, then tears the stack down unless E2E_KEEP=1.
  if ! have docker; then record FAIL "e2e" "docker not available"; return; fi
  if ! have npx;    then record FAIL "e2e" "npx not available"; return; fi

  local stamp logdir
  stamp="$(date +%Y%m%d-%H%M%S)"
  # Playwright clears test-results at startup; wrapper logs must survive it.
  logdir="${ROOT}/e2e/logs/verify-${stamp}"
  if ! mkdir -p "${logdir}"; then
    record FAIL "e2e logs" "cannot create ${logdir}"
    return
  fi

  # Install when either half is missing, not only node_modules: a run that
  # died between `npm ci` and the browser download (or a Playwright upgrade,
  # which wants a new browser build) left node_modules behind, and every later
  # run then skipped the install and failed each test with "Executable doesn't
  # exist". `playwright install --dry-run` would name the path but not whether
  # it exists, so ask Node for the executable Playwright will launch.
  if [ ! -d e2e/node_modules ] || ! (cd e2e && node -e \
      "process.exit(require('fs').existsSync(require('playwright').chromium.executablePath()) ? 0 : 1)" \
      >/dev/null 2>&1); then
    run_check "e2e install" bash -c "cd e2e && npm ci && npx playwright install chromium"
    last_passed || return
  fi

  run_check "e2e stack up" e2e/scripts/up.sh
  if last_passed; then
    run_check "e2e journeys${*:+ ($*)}" bash -c 'cd e2e && npx playwright test "$@"' _ "$@"
  fi

  echo
  echo "━━ collecting E2E logs → ${logdir}"
  docker compose --project-name "${E2E_PROJECT:-vms-e2e}" --env-file e2e/e2e.env \
    -f docker-compose.yml -f docker-compose.bridge.yml -f e2e/docker-compose.e2e.yml \
    logs --no-color --timestamps > "${logdir}/stack.log" 2>&1 || true
  docker compose --project-name "${E2E_PROJECT:-vms-e2e}" --env-file e2e/e2e.env \
    -f docker-compose.yml -f docker-compose.bridge.yml -f e2e/docker-compose.e2e.yml \
    ps -a > "${logdir}/ps.txt" 2>&1 || true
  echo "   stack.log, ps.txt; Playwright traces/videos are under e2e/test-results/"

  if [ "${E2E_KEEP:-0}" = "1" ]; then
    echo "   E2E_KEEP=1: stack left running (e2e/scripts/down.sh -v to remove)"
  else
    e2e/scripts/down.sh -v >/dev/null 2>&1 || true
  fi
}

# ── Quick mode: map changed paths to checks ─────────────────────────────────

changed_files() {
  local mb committed staged untracked
  # An unavailable baseline must never turn a clean feature branch into an
  # empty plan. Fail explicitly so the caller can choose an available BASE.
  if ! mb="$(git merge-base HEAD "${BASE}" 2>/dev/null)"; then
    echo "Cannot compare HEAD with BASE=${BASE}; choose an available ref with a common ancestor." >&2
    return 1
  fi
  committed="$(git diff --name-only "${mb}")" || return 1
  staged="$(git diff --name-only --cached)" || return 1
  untracked="$(git ls-files --others --exclude-standard)" || return 1
  printf '%s\n' "${committed}" "${staged}" "${untracked}" | sort -u
}

plan_quick() {
  # Sets PLAN_SERVICES, PLAN_DB, PLAN_FRONTEND, PLAN_STATIC, PLAN_LINT, PLAN_E2E_HINT
  PLAN_SERVICES=""; PLAN_DB=""; PLAN_FRONTEND=0; PLAN_STATIC=0; PLAN_LINT=0; PLAN_E2E_HINT=""
  local f svc files n_services=0 e2e_changed=0
  # Process substitution hides the producer's status from the while loop.
  files="$(changed_files)" || return 1
  while IFS= read -r f; do
    [ -z "${f}" ] && continue
    # Lint is by file type, wherever the file lives, so it is matched on its
    # own rather than inside the path cases below.
    case "${f}" in
      *.py|*.sh|vms|ruff.toml|tests/requirements-lint.txt) PLAN_LINT=1 ;;
    esac
    case "${f}" in
      services/*)
        svc="${f#services/}"; svc="${svc%%/*}"
        case " ${PLAN_SERVICES} " in *" ${svc} "*) ;; *) PLAN_SERVICES="${PLAN_SERVICES} ${svc}"; n_services=$((n_services+1)) ;; esac
        # config.py feeds the generated configuration reference.
        case "${f}" in */tests/*|*/test_*|services/camera-mgmt/backend/config.py) PLAN_STATIC=1 ;; esac
        ;;
      frontend-react/*)
        PLAN_FRONTEND=1
        case "${f}" in *.test.ts|*.test.tsx) PLAN_STATIC=1 ;; esac
        ;;
      docker-compose*.yml|deploy/*|tests/*|.env.example|scripts/coverage_ledger.py|scripts/config_reference.py|\
      scripts/verify.sh|TESTING.md|docs/guides/configuration.md)
        PLAN_STATIC=1 ;;
      e2e/*)
        PLAN_STATIC=1; e2e_changed=1 ;;
    esac
  done <<<"${files}"

  PLAN_SERVICES="${PLAN_SERVICES# }"
  # A changed service with PostgreSQL suites runs them too: the stub suites
  # cannot see migrations, transactions or races, and those are what change.
  for svc in ${PLAN_SERVICES}; do
    [ -n "$(db_suites "${svc}")" ] && PLAN_DB="${PLAN_DB} ${svc}"
  done
  PLAN_DB="${PLAN_DB# }"
  [ "${e2e_changed}" = 1 ] && PLAN_E2E_HINT="${PLAN_E2E_HINT}; e2e/ changed — run the affected spec"
  [ "${n_services}" -gt 1 ] && PLAN_E2E_HINT="${PLAN_E2E_HINT}; ${n_services} services changed (cross-service)"
  case " ${PLAN_SERVICES} " in *" nvr "*) PLAN_E2E_HINT="${PLAN_E2E_HINT}; nvr changed — run e2e j6-recording j7-playback" ;; esac
  PLAN_E2E_HINT="${PLAN_E2E_HINT#; }"
}

plan_e2e() {
  # Sets PLAN_E2E to "all", "none" or space-separated spec names.
  #
  # ONE MAPPING, USED TWICE: quick mode's recommendation and the e2e workflow's
  # choice of journeys on a pull request. Paths are matched most specific
  # first; anything that changes the appliance itself (harness, compose,
  # deploy, migrations) runs every journey, and a test-only change runs none.
  local files f all=0 specs=""
  files="$(changed_files)" || return 1
  _e2e_add() {
    local s
    for s in "$@"; do
      case " ${specs} " in *" ${s} "*) ;; *) specs="${specs} ${s}" ;; esac
    done
  }
  while IFS= read -r f; do
    [ -z "${f}" ] && continue
    case "${f}" in
      e2e/tests/*.spec.ts)          _e2e_add "$(basename "${f}" .spec.ts)" ;;
      e2e/*|docker-compose*.yml|deploy/*|services/*/migrations/*) all=1 ;;
      services/*/tests/*|frontend-react/*.test.ts|frontend-react/*.test.tsx) ;;
      services/nvr/*)               _e2e_add j6-recording j7-playback ;;
      services/camera-mgmt/backend/routers/quality.py|services/camera-mgmt/backend/services/quality/*|\
      services/camera-mgmt/backend/models/quality.py|services/camera-mgmt/backend/routers/annotations.py|\
      services/camera-mgmt/backend/services/annotations/*|services/camera-mgmt/backend/services/event_delivery/*)
                                    _e2e_add j11-quality-review ;;
      services/camera-mgmt/backend/routers/events.py|services/camera-mgmt/backend/services/events/*)
                                    _e2e_add j10-ai-opt-in j11-quality-review ;;
      # Camera deletion tells the search index and the frame broker to drop the
      # camera (j9), so these keep the camera journeys the fallback gave them.
      services/camera-mgmt/backend/services/search/*)
                                    _e2e_add j8-search-isolation j10-ai-opt-in \
                                             j3-onboarding j4-camera-status j9-camera-deletion ;;
      # The analytics editors' stale-save check (j12), plus what the camera
      # fallback below gave these files.
      services/camera-mgmt/backend/routers/camera_analytics.py|services/camera-mgmt/backend/routers/ptz.py|\
      services/camera-mgmt/backend/services/analytics/analytics_revision.py)
                                    _e2e_add j12-analytics-stale-save \
                                             j3-onboarding j4-camera-status j9-camera-deletion ;;
      services/camera-mgmt/backend/services/analytics/*)
                                    _e2e_add j8-search-isolation j10-ai-opt-in j11-quality-review \
                                             j3-onboarding j4-camera-status j9-camera-deletion ;;
      services/camera-mgmt/backend/security.py|services/camera-mgmt/backend/services/policy.py)
                                    _e2e_add j1-login j2-auth-failure identity j11-quality-review ;;
      services/camera-mgmt/*)       _e2e_add j3-onboarding j4-camera-status j9-camera-deletion ;;
      services/smartsearch/*|services/frames/*) _e2e_add j8-search-isolation j10-ai-opt-in ;;
      frontend-react/src/pages/quality/*|frontend-react/src/lib/quality.ts) _e2e_add j11-quality-review ;;
      frontend-react/src/pages/live/*) _e2e_add j5-live-view ;;
      frontend-react/src/pages/playback/*) _e2e_add j7-playback ;;
      frontend-react/src/pages/smartsearch/*) _e2e_add j8-search-isolation ;;
      frontend-react/src/pages/wizard/*|frontend-react/src/pages/cameras/*)
                                    _e2e_add j3-onboarding j4-camera-status j9-camera-deletion ;;
      frontend-react/src/pages/config/tabs/AiTab.tsx|frontend-react/src/pages/config/tabs/AnalyticsTab.tsx|\
      frontend-react/src/pages/config/analytics/*|frontend-react/src/pages/config/PresetViewScope.tsx)
                                    _e2e_add j12-analytics-stale-save j1-login ;;
      frontend-react/src/lib/auth*|frontend-react/src/layout/*|frontend-react/src/main.tsx)
                                    _e2e_add j1-login j2-auth-failure ;;
      # Any other SPA change must at least still load and sign in.
      frontend-react/*)             _e2e_add j1-login ;;
    esac
  done <<<"${files}"
  specs="${specs# }"
  if [ "${all}" = 1 ]; then PLAN_E2E="all"
  elif [ -n "${specs}" ]; then PLAN_E2E="${specs}"
  else PLAN_E2E="none"; fi
}

print_plan() {
  echo "Quick mode, diff against ${BASE}:"
  echo "  services : ${PLAN_SERVICES:-none}"
  echo "  db       : ${PLAN_DB:-none}"
  echo "  frontend : $([ "${PLAN_FRONTEND}" = 1 ] && echo yes || echo no)"
  echo "  static   : $([ "${PLAN_STATIC}" = 1 ] && echo yes || echo no)"
  echo "  lint     : $([ "${PLAN_LINT}" = 1 ] && echo yes || echo no)"
  echo "  e2e      : not run in quick mode${PLAN_E2E_HINT:+ — recommended: ${PLAN_E2E_HINT}}"
  if plan_e2e 2>/dev/null && [ "${PLAN_E2E}" != "none" ]; then
    echo "  journeys : ${PLAN_E2E} → scripts/verify.sh e2e$([ "${PLAN_E2E}" = all ] || echo " ${PLAN_E2E}")"
  fi
}

run_quick() {
  if ! plan_quick; then
    record FAIL "quick plan" "could not determine changed files against ${BASE}"
    return
  fi
  print_plan
  if [ -z "${PLAN_SERVICES}" ] && [ "${PLAN_FRONTEND}" = 0 ] && [ "${PLAN_STATIC}" = 0 ] \
     && [ "${PLAN_LINT}" = 0 ]; then
    record SKIP "quick" "no files changed that map to a check"
    return
  fi
  local s
  for s in ${PLAN_SERVICES}; do check_service "${s}"; done
  if [ -n "${PLAN_DB}" ]; then
    local db_files=()
    for s in ${PLAN_DB}; do
      # shellcheck disable=SC2207
      db_files+=($(db_suites "${s}"))
    done
    check_db "${db_files[@]}"
  fi
  [ "${PLAN_FRONTEND}" = 1 ] && check_frontend
  [ "${PLAN_STATIC}" = 1 ] && check_static
  [ "${PLAN_LINT}" = 1 ] && check_lint
  [ -n "${PLAN_E2E_HINT}" ] && record SKIP "e2e" "recommended: ${PLAN_E2E_HINT} → scripts/verify.sh e2e"
  return 0
}

# ── Summary ─────────────────────────────────────────────────────────────────

summary() {
  echo
  echo "════════ verify summary ════════"
  local r status name detail
  for r in ${RESULTS[@]+"${RESULTS[@]}"}; do
    IFS='|' read -r status name detail <<<"${r}"
    printf '  %-4s  %-28s %s\n' "${status}" "${name}" "${detail}"
  done
  [ "${#RESULTS[@]}" -eq 0 ] && echo "  (nothing ran)"
  if [ "${FAILED}" = 1 ]; then
    echo "RESULT: FAIL$([ "${STRICT:-0}" = 1 ] && echo ' (STRICT=1: a SKIP counts as a failure)')"
  else echo "RESULT: PASS (SKIPs above were not verified)"; fi
}

usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

# ── Dispatch ────────────────────────────────────────────────────────────────

mode="${1:-quick}"; [ $# -gt 0 ] && shift
case "${mode}" in
  quick)     run_quick ;;
  --list|list) plan_quick || exit 1; print_plan; exit 0 ;;
  service)
    [ $# -eq 0 ] && { echo "usage: $0 service <name> [name ...]"; exit 2; }
    for s in "$@"; do check_service "${s}"; done ;;
  frontend)  check_frontend ;;
  static)    check_static ;;
  lint)      check_lint ;;
  db)        check_db "$@" ;;
  all)
    for s in ${PINNED_SERVICES} ${LEAN_SERVICES} device-gateway; do check_service "${s}"; done
    check_db
    check_frontend
    check_static
    check_lint ;;
  e2e)       check_e2e "$@" ;;
  e2e-plan)  plan_e2e || exit 1; echo "${PLAN_E2E}"; exit 0 ;;
  -h|--help|help) usage; exit 0 ;;
  *) echo "unknown mode: ${mode}"; usage; exit 2 ;;
esac

summary
exit "${FAILED}"
