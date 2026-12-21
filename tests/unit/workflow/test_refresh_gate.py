"""Tests for reviewstats.refresh_gate: the first scheduled slot that GitHub
starts each week refreshes, and the later slots skip."""

from datetime import datetime, timezone

import pytest

from reviewstats.refresh_gate import refreshed_this_week, should_refresh

MON = datetime(2026, 12, 21, 4, 17, tzinfo=timezone.utc)  # Sun 20:17 PST
DONE = ["fix: x", "weekly: 2026-W52 refresh"]


@pytest.mark.parametrize("subjects, expected", [
    ([], False),
    (["weekly: 2026-W51 refresh", "fix: x"], False),
    (DONE, True),
    # A developer commit that only mentions the week is not a refresh.
    (["docs: explain weekly: 2026-W52 refresh"], False),
])
def test_refreshed_this_week(subjects, expected):
    assert refreshed_this_week(subjects, MON) is expected


def test_week_label_matches_the_commit_step():
    """refresh.yml names its commit with `date -u +'%G-W%V'`; check the
    ISO-year edge where it differs from the calendar year."""
    new_year = datetime(2027, 1, 4, 4, 17, tzinfo=timezone.utc)
    label = new_year.strftime("%G-W%V")
    assert label == "2027-W01"
    assert refreshed_this_week([f"weekly: {label} refresh"], new_year)


def test_scheduled_run_refreshes_until_the_week_is_done():
    assert should_refresh("schedule", [], MON) is True
    assert should_refresh("schedule", DONE, MON) is False


def test_manual_runs_always_refresh():
    assert should_refresh("workflow_dispatch", DONE, MON) is True
