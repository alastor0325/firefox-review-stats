#!/usr/bin/env python3
"""Check that the weekly refresh updated the media test-health page.

`fetch_test_health.py` runs with continue-on-error in the weekly workflow,
so a failed fetch leaves last week's data in place and the build still
passes. This check runs after the page is rendered and fails when the data
or the page is stale, incomplete, or has collapsed since the last point:

    python check_test_health.py [--team playback] [--max-age-days 3]

It reads only local files. On GitHub Actions it also writes the result to
the job summary and as error annotations.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from reviewstats.testhealth import GROUPS, MEDIA_TASKS

ENGINES = ("firefox", "chrome", "safari", "edge")
# A group's applicable-test total may move this much between two weekly
# points; more means a parser or source broke, not that tests changed.
MAX_SWING = 0.25


def check(team_dir: Path, now: datetime, max_age_days: float) -> list[str]:
    problems: list[str] = []
    data_path = team_dir / "data_testhealth.json"
    if not data_path.exists():
        return [f"{data_path} is missing"]
    d = json.loads(data_path.read_text(encoding="utf-8"))

    fetched = datetime.fromisoformat(d.get("fetched_at") or "1970-01-01T00:00:00+00:00")
    age = (now - fetched).total_seconds() / 86400
    if age > max_age_days:
        problems.append(f"data is {age:.1f} days old (fetched_at {d.get('fetched_at')}); "
                        "the fetch step failed or did not run")
    for key in ("revision", "decision_revision", "searchfox_rev"):
        if not d.get(key):
            problems.append(f"{key} is empty")

    tasks = d.get("tasks") or {}
    groups = tasks.get("groups") or {}
    for g in GROUPS:
        gv = groups.get(g)
        if not gv:
            problems.append(f"tasks: platform {g} is missing")
            continue
        for t in MEDIA_TASKS:
            if t not in (gv.get("tasks") or {}):
                problems.append(f"tasks: {g} has no entry for {t}")
        if not gv.get("applicable"):
            problems.append(f"tasks: {g} has no applicable tests")
    for t in MEDIA_TASKS:
        if not (tasks.get("tests") or {}).get(t):
            problems.append(f"tasks: {t} has no tests")
    if set(d.get("task_defs") or {}) != set(MEDIA_TASKS):
        problems.append("task_defs does not have all media tasks")
    if not d.get("test_defs"):
        problems.append("test_defs is empty: the per-test Searchfox links are gone")

    io = d.get("interop") or {}
    missing = [b for b in ENGINES if b not in (io.get("runs") or {})]
    if missing:
        problems.append(f"interop: no wpt.fyi run for {', '.join(missing)}")
    # A directory with no tests (`media` holds only resources) is not shown.
    dirs = {k: v for k, v in (io.get("dirs") or {}).items() if v.get("tests")}
    if not dirs:
        problems.append("interop: no WPT area has tests")
    for name, r in dirs.items():
        st = (r.get("subtests") or {}).get("firefox")
        if not st or not st[1]:
            problems.append(f"interop: {name} has no Firefox subtest count")

    hist_path = team_dir / "data_tasks_history.json"
    hist = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.exists() else []
    if not hist:
        problems.append(f"{hist_path} has no points")
    else:
        last = hist[-1]
        if last["date"] != fetched.date().isoformat():
            problems.append(f"trend: newest point is {last['date']}, not the fetch date "
                            f"{fetched.date().isoformat()}")
        if len(hist) > 1:
            prev = hist[-2]
            for g, v in last["groups"].items():
                old = (prev["groups"].get(g) or {}).get("applicable")
                new = v.get("applicable")
                if old and new is not None and abs(new - old) / old > MAX_SWING:
                    problems.append(f"trend: {g} applicable tests moved {old} -> {new} "
                                    f"between {prev['date']} and {last['date']}")

    page = team_dir / "index.html"
    if not page.exists():
        problems.append(f"{page} is missing")
    else:
        html = page.read_text(encoding="utf-8")
        m = re.search(r'TESTHEALTH = .*?"fetched_at": *"([^"]*)"', html, re.S)
        if not m:
            problems.append("page: no test-health data embedded")
        elif m.group(1) != d.get("fetched_at"):
            problems.append(f"page: embeds data fetched {m.group(1)}, not {d.get('fetched_at')}; "
                            "the render ran before the fetch or failed")
        for el in ("th-score", "th-trend", "th-grid", "th-jobs", "th-interop"):
            if f'id="{el}"' not in html:
                problems.append(f"page: section #{el} is missing")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--team", default="playback")
    ap.add_argument("--max-age-days", type=float, default=3)
    a = ap.parse_args(argv)
    problems = check(Path(a.team), datetime.now(timezone.utc), a.max_age_days)
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for p in problems:
        print(f"::error title=Media test health::{p}" if in_ci else f"FAIL {p}")
    if not problems:
        print(f"OK {a.team}: test-health data and page are current")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("### Media test health\n\n")
            f.write("\n".join(f"- {p}" for p in problems) + "\n" if problems
                    else "Data and page are current.\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
