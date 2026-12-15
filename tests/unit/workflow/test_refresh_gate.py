"""Tests for reviewstats.refresh_gate: which scheduled slot owns 09:00 Pacific."""

from datetime import datetime, timezone

import pytest

from reviewstats.refresh_gate import (
    SLOT_OFFSET,
    pacific_utc_offset_hours,
    should_refresh,
)

PDT_CRON, PST_CRON = "0 16 * * 1", "0 17 * * 1"


@pytest.mark.parametrize("cron, offset, expected", [
    (PDT_CRON, -7, True),    # summer: 16:00 UTC is 09:00 PDT
    (PDT_CRON, -8, False),   # winter: 16:00 UTC is 08:00 PST
    (PST_CRON, -8, True),    # winter: 17:00 UTC is 09:00 PST
    (PST_CRON, -7, False),   # summer: 17:00 UTC is 10:00 PDT
])
def test_exactly_one_slot_runs_per_season(cron, offset, expected):
    assert set(SLOT_OFFSET) == {PDT_CRON, PST_CRON}
    assert should_refresh("schedule", cron, offset) is expected


@pytest.mark.parametrize("offset", [-7, -8])
def test_manual_runs_always_refresh(offset):
    assert should_refresh("workflow_dispatch", "", offset) is True


def test_unknown_schedule_does_not_refresh():
    """A cron added to the workflow but not to the gate must not double-run."""
    assert should_refresh("schedule", "0 3 * * 1", -8) is False


@pytest.mark.parametrize("when, expected", [
    (datetime(2026, 12, 14, 17, tzinfo=timezone.utc), -8),
    (datetime(2026, 7, 13, 16, tzinfo=timezone.utc), -7),
    # Monday right after each DST switch (switches happen on Sundays).
    (datetime(2026, 3, 9, 16, tzinfo=timezone.utc), -7),
    (datetime(2026, 11, 2, 17, tzinfo=timezone.utc), -8),
])
def test_pacific_offset(when, expected):
    assert pacific_utc_offset_hours(when) == expected

