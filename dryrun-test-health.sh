#!/usr/bin/env bash
#
# Dry run of the weekly refresh steps that update the media Tests subview.
#
# Runs, in a throwaway git worktree of HEAD, the same commands as
# .github/workflows/refresh.yml in the same order: the unit tests, the
# test-health fetch, the page render (analyze_git.py, with summaries off so
# no Copilot or Anthropic call is made), and check_test_health.py. It then
# lists what the workflow's commit step would stage. It never commits or
# pushes, and it removes the worktree at the end.
#
#   ./dryrun-test-health.sh            # keep nothing
#   KEEP=1 ./dryrun-test-health.sh     # keep the worktree to inspect it
#
# Needs network access (Taskcluster, GitHub, wpt.fyi, Searchfox, Bugzilla)
# and a GitHub token for analyze_git.py (GH_TOKEN, or `gh auth token`).

set -euo pipefail
cd "$(dirname "$0")"
REPO=$(pwd)
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

WT=$(mktemp -d "${TMPDIR:-/tmp}/review-stats-dryrun.XXXXXX")
cleanup() {
  if [ -z "${KEEP:-}" ]; then
    git -C "$REPO" worktree remove --force "$WT" >/dev/null 2>&1 || true
    rm -rf "$WT"
  else
    echo "Kept the worktree at $WT (remove it with: git worktree remove --force $WT)"
  fi
}
trap cleanup EXIT

git worktree add --detach "$WT" HEAD >/dev/null
# The workflow restores this cache between runs; reuse the local one.
[ -d "$REPO/.commit_files_cache" ] && ln -s "$REPO/.commit_files_cache" "$WT/.commit_files_cache"
cd "$WT"
export GH_TOKEN="${GH_TOKEN:-$(gh auth token 2>/dev/null || true)}"

step() { echo; echo "== $*"; }

step "Run unit + integration tests"
"$PY" -m pytest -q tests/

step "Fetch media test health"
# continue-on-error in the workflow: a failure here must still reach the check.
"$PY" fetch_test_health.py || echo "fetch_test_health.py failed (exit $?); the workflow continues"

step "Generate landing report (renders every team page)"
REVIEW_STATS_SUMMARY_BACKEND=off "$PY" analyze_git.py

step "Files the commit step would stage"
TEAM_DIRS=$("$PY" -c 'import os; from reviewstats.teams import TEAMS; print(" ".join(f"{s}/" for s in TEAMS if os.path.isdir(s)))')
# shellcheck disable=SC2086
git add -A index.html $TEAM_DIRS raw_data/ .summary_cache/
git diff --cached --stat -- playback/ | tail -15

step "Check media test health is current"
"$PY" check_test_health.py
