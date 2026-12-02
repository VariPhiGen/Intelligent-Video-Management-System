#!/usr/bin/env bash
# purge-pip-cache.sh — empty a self-hosted runner's pip cache once a week.
#
# setup-python moves the pip cache through Actions only on GitHub-hosted
# runners (tests.yml, "Dependency-cache transfers are hosted-only"), so a
# self-hosted runner keeps pip's own cache on its disk, and pip never trims it:
# it grows with every requirements change, for every Python version. A
# scheduled workflow cannot clean it, because a job lands on one runner that
# matches its labels and most runners share the one `cpu` label. So every
# Python job calls this before it installs: the first job on a runner each week
# empties the cache, and that job downloads its wheels again.
#
# Housekeeping must not fail a test job: anything unexpected is a warning.
#
# Usage: scripts/ci/purge-pip-cache.sh   (PYTHON, MAX_AGE_DAYS optional)
set -uo pipefail

PYTHON="${PYTHON:-python}"
MAX_AGE_DAYS="${MAX_AGE_DAYS:-7}"

# GitHub-hosted runners start with an empty disk every job.
[ "${RUNNER_ENVIRONMENT:-}" = self-hosted ] || exit 0

if ! dir="$("${PYTHON}" -m pip cache dir 2>/dev/null)" || [ -z "${dir}" ]; then
  echo "::warning::pip cache dir unavailable; not purging"
  exit 0
fi
# A cache directory is never the filesystem root or the home directory itself.
case "${dir}" in /|"${HOME:-/}"|"${HOME:-/}/") echo "::warning::refusing to purge ${dir}"; exit 0 ;; esac

stamp="${dir}/.purged"
if [ -f "${stamp}" ] && [ -z "$(find "${stamp}" -mtime +"$((MAX_AGE_DAYS - 1))" 2>/dev/null)" ]; then
  exit 0   # purged within the last MAX_AGE_DAYS days
fi

before="$(du -sh "${dir}" 2>/dev/null | cut -f1)"
# `pip cache purge` exits 1 on an empty cache in older pip; deleting the
# directory's contents does the same on every version.
if rm -rf "${dir:?}" && mkdir -p "${dir}" && touch "${stamp}"; then
  echo "pip cache purged: ${dir} (${before:-0} freed); next purge in ${MAX_AGE_DAYS} days"
else
  echo "::warning::could not purge ${dir}"
fi
exit 0
