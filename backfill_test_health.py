"""Backfill the Tests subview's trend: one Gecko-harness point per week.

Each point reruns the same evaluation on that day's test-info artifact and
that revision's task graph, so the trend uses the same rules as today's
numbers. Taskcluster keeps these artifacts for about a year.

  python backfill_test_health.py --weeks 52
"""

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import fetch_test_health as F

PUSHDATE_NS = "gecko.v2.mozilla-central.pushdate.{d}.latest.source.test-info-all"
DECISION_BY_REV = "gecko.v2.mozilla-central.revision.{rev}.taskgraph.decision"
HG2GIT = "https://lando.moz.tools/api/hg2git/firefox/{rev}"
GIT2HG = "https://lando.moz.tools/api/git2hg/firefox/{rev}"


def _labels(rev: str) -> list[str]:
    """target-tasks.json for a revision; the index uses hg or git hashes
    depending on the date, so both are tried."""
    tried = [rev]
    try:
        tried.append(F._json(GIT2HG.format(rev=rev))["hg_hash"])
    except (*F.NETWORK_ERRORS, KeyError):
        pass
    for r in tried:
        try:
            return F._json(f"{F.TC_INDEX}/{DECISION_BY_REV.format(rev=r)}"
                           "/artifacts/public/target-tasks.json", timeout=300)
        except F.NETWORK_ERRORS:
            continue
    raise ValueError(f"no decision task for {rev[:12]}")


def git_rev(rev: str) -> str:
    """The GitHub commit for a revision; artifacts before the move to git
    carry Mercurial hashes."""
    try:
        return F._json(HG2GIT.format(rev=rev))["git_hash"]
    except (*F.NETWORK_ERRORS, KeyError):
        return rev


def point_for(day: date, team: str) -> str | None:
    ns = PUSHDATE_NS.format(d=day.strftime("%Y.%m.%d"))
    task = F._task(ns)
    rev = task["payload"]["env"]["GECKO_HEAD_REV"]
    info = F._json(f"{F.TC_INDEX}/{ns}/artifacts/public/test-info-all-tests.json", timeout=600)
    labels = _labels(rev)
    tests = [t for group in info["tests"].values() for t in group]
    grev = git_rev(rev)
    texts, manifest, reftests, configs = F.gecko_snapshot(tests, grev, labels)
    F.update_history(day.isoformat(), grev, manifest, reftests, Path(team) / F.HISTORY.name)
    F.update_tasks_history(day.isoformat(), grev, F.media_tasks(tests, texts, configs, None),
                           Path(team) / F.TASKS_HISTORY.name)
    return grev


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--weeks", type=int, default=52)
    ap.add_argument("--team", default="playback")
    ap.add_argument("--redo", action="store_true",
                    help="Recompute weeks that the history already has.")
    a = ap.parse_args(argv)
    # Mondays, oldest first; the weekly refresh adds the newest point.
    start = date.today() - timedelta(days=date.today().weekday())
    failed = 0
    hist = Path(a.team) / F.TASKS_HISTORY.name
    done = {h["date"] for h in F.json.loads(hist.read_text())} if hist.exists() else set()
    for w in range(a.weeks, 0, -1):
        day = start - timedelta(weeks=w)
        if day.isoformat() in done and not a.redo:
            continue
        try:
            rev = point_for(day, a.team)
            print(f"{day} {rev[:12]}", file=sys.stderr)
        except (*F.NETWORK_ERRORS, KeyError, ValueError) as e:
            failed += 1
            print(f"{day} skipped: {e}", file=sys.stderr)
    return 1 if failed == a.weeks else 0


if __name__ == "__main__":
    sys.exit(main())
