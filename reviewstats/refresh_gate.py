"""Decide whether a weekly-refresh run should do the work.

GitHub cron is UTC only. A `timezone:` key on the schedule entry
(2026-11-30) made GitHub start no scheduled runs at all. So refresh.yml
fires at both 16:00 and 17:00 UTC every Monday, and this gate lets only
the slot that is 09:00 Pacific that day continue.

Run as a script, it prints `run=true` or `run=false` for $GITHUB_OUTPUT.
"""

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Monday cron slot -> the Pacific UTC offset at which it is 09:00 local.
SLOT_OFFSET = {
    "0 16 * * 1": -7,  # PDT
    "0 17 * * 1": -8,  # PST
}


def pacific_utc_offset_hours(when: datetime) -> int:
    """UTC offset of America/Los_Angeles at `when`, in whole hours."""
    offset = when.astimezone(ZoneInfo("America/Los_Angeles")).utcoffset()
    return int(offset.total_seconds() // 3600)


def should_refresh(event: str, schedule: str, pacific_offset: int) -> bool:
    """True for manual runs, and for the scheduled slot that is 09:00 Pacific.

    DST switches on a Sunday, so a scheduled run that GitHub starts hours
    late on Monday still sees the offset its slot was meant for.
    """
    if event != "schedule":
        return True
    return SLOT_OFFSET.get(schedule) == pacific_offset


def main() -> None:
    run = should_refresh(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("SCHEDULE", ""),
        pacific_utc_offset_hours(datetime.now(timezone.utc)),
    )
    print(f"run={str(run).lower()}")


if __name__ == "__main__":
    main()
