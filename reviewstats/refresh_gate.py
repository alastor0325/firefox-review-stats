"""Decide whether a weekly-refresh run should do the work.

The dashboard must be fresh by Monday 09:00 Pacific. GitHub starts this
repo's scheduled runs hours after their slot (10 and 12 hours late on
Nov 16 and Nov 23 2026) and sometimes not at all, so a single slot near
09:00 cannot promise that. refresh.yml fires several slots from Sunday
evening Pacific on (the times live there), and this gate lets the first
one GitHub starts refresh; later slots see that week's `weekly:` commit
on main and skip. Manual dispatches always run.

The slots are plain UTC crons. A `timezone:` key on the schedule entry
(2026-11-30) made GitHub start no scheduled runs at all, so DST just
moves each slot one hour in Pacific time, which the spacing absorbs.

Run as a script, it reads recent commit subjects of live main on stdin
(refresh.yml fetches them from the API, because the run's own checkout
is the SHA from when the run was queued and can miss a refresh that
landed since) and prints `run=true` or `run=false` for $GITHUB_OUTPUT.
"""

import os
import sys
from datetime import datetime, timezone

from reviewstats.metrics import iso_week


def refreshed_this_week(subjects: list[str], now: datetime) -> bool:
    """True if a subject is the refresh commit for the ISO week of `now`.

    Must match refresh.yml's `weekly: $(date -u +'%G-W%V refresh')`.
    """
    return f"weekly: {iso_week(now)} refresh" in subjects


def should_refresh(event: str, subjects: list[str], now: datetime) -> bool:
    """True for manual runs, and for scheduled runs whose week is not done."""
    return event != "schedule" or not refreshed_this_week(subjects, now)


def main() -> None:
    run = should_refresh(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        sys.stdin.read().splitlines(),
        datetime.now(timezone.utc),
    )
    print(f"run={str(run).lower()}")


if __name__ == "__main__":
    main()
