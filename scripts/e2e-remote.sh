#!/usr/bin/env bash
# e2e-remote.sh — run E2E journeys on GitHub Actions for the pushed branch,
# wait for the result, and bring the logs back.
#
#   scripts/e2e-remote.sh                 the journeys `verify.sh e2e-plan` names
#   scripts/e2e-remote.sh all             every journey
#   scripts/e2e-remote.sh j11-quality-review j7-playback
#
# Triggers .github/workflows/e2e.yml (workflow_dispatch, `specs` input) on the
# current branch. The journeys run on the self-hosted CI runner inside their own
# compose project (vms-e2e); nothing starts on this computer.
#
# ACTIONS ONLY SEES WHAT IS PUSHED. This script refuses to run with uncommitted
# or unpushed changes rather than test an older commit and report it as this
# one. It never commits or pushes: that is the person's decision (AGENTS.md).
#
# Needs the GitHub CLI, signed in (`gh auth login`). Artifacts (Playwright
# traces, stack logs) land in e2e/logs/remote-<run id>/.
#
# Exit status: 0 only if the run concluded "success".
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}" || exit 1

WORKFLOW="e2e.yml"

fail() { echo "e2e-remote: $*" >&2; exit 1; }

command -v gh >/dev/null 2>&1 || fail "the GitHub CLI (gh) is not installed"
gh auth status >/dev/null 2>&1 || fail "gh is not signed in — run: gh auth login"

branch="$(git branch --show-current)"
[ -n "${branch}" ] || fail "not on a branch (detached HEAD)"

if [ -n "$(git status --porcelain)" ]; then
  fail "uncommitted changes — commit and push them first; Actions only tests what is pushed"
fi
git fetch -q origin "${branch}" 2>/dev/null \
  || fail "branch '${branch}' is not on origin — push it first"
sha="$(git rev-parse HEAD)"
[ "${sha}" = "$(git rev-parse "origin/${branch}")" ] \
  || fail "local '${branch}' differs from origin/${branch} — push first"

specs="$*"
if [ -z "${specs}" ]; then
  specs="$(scripts/verify.sh e2e-plan)" || fail "could not plan the journeys (see above)"
fi
if [ "${specs}" = "none" ]; then
  echo "e2e-remote: the plan names no journeys for this change; nothing to run."
  exit 0
fi
printf '%s' "${specs}" | grep -qE '^[a-z0-9 -]+$' \
  || fail "specs must be \"all\" or spec names, got: ${specs}"

started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "▸ ${WORKFLOW} on ${branch} @ ${sha:0:9}: ${specs}"
gh workflow run "${WORKFLOW}" --ref "${branch}" -f specs="${specs}" \
  || fail "could not start the workflow"

# The dispatch call returns no run id; find this run by commit and start time.
run_id=""
for _ in $(seq 1 30); do
  run_id="$(gh run list --workflow "${WORKFLOW}" --branch "${branch}" \
            --event workflow_dispatch --limit 10 \
            --json databaseId,headSha,createdAt \
            --jq ".[] | select(.headSha == \"${sha}\" and .createdAt >= \"${started}\") | .databaseId" \
            | head -1)"
  [ -n "${run_id}" ] && break
  sleep 2
done
[ -n "${run_id}" ] || fail "the run did not appear within 60 s — check the Actions tab"

echo "▸ run ${run_id}: $(gh run view "${run_id}" --json url --jq .url)"
gh run watch "${run_id}" --exit-status >/dev/null 2>&1
conclusion="$(gh run view "${run_id}" --json conclusion --jq .conclusion)"

logdir="e2e/logs/remote-${run_id}"
mkdir -p "${logdir}"
gh run download "${run_id}" -D "${logdir}" >/dev/null 2>&1 || true
gh run view "${run_id}" --log-failed > "${logdir}/failed-steps.log" 2>/dev/null || true

echo
echo "════════ e2e-remote ════════"
echo "  run        ${run_id}"
echo "  journeys   ${specs}"
echo "  conclusion ${conclusion:-unknown}"
echo "  logs       ${logdir}/ (Playwright traces, stack logs, failed-steps.log)"
[ "${conclusion}" = "success" ]
