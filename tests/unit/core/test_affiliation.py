"""Tests for the Mozilla-handle list used by the request origin split."""

from reviewstats.affiliation import MOZILLA_HANDLES, mozilla_handles
from reviewstats.teams import PLAYBACK_TEAM, TEAMS, WEBRTC_TEAM


def test_other_teams_members_count_as_mozilla():
    moz = mozilla_handles(TEAMS.values())
    assert "chunmin" in PLAYBACK_TEAM.members
    assert "chunmin" not in WEBRTC_TEAM.members
    assert "chunmin" in moz


def test_curated_list_is_included_and_approved_reviewers_are_not():
    moz = mozilla_handles(TEAMS.values())
    assert MOZILLA_HANDLES <= moz
    assert "stransky" in PLAYBACK_TEAM.approved_reviewers
    assert "stransky" not in moz
