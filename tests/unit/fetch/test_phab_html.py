"""Tests for the Phabricator HTML timeline parser.

Uses tests/fixtures/D299302.html — a real revision page snapshotted into
the repo so tests run offline.
"""

from datetime import datetime, timezone
from pathlib import Path

from reviewstats.phab_html import (
    Event,
    extract_author_handle,
    first_member_review_action,
    parse_timeline,
)


# tests/fixtures/ lives under the `tests/` root, two up from this
# file (tests/unit/fetch/ → tests/).
_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "D299302.html"
)


def _events():
    return parse_timeline(_FIXTURE.read_text(encoding="utf-8"))


class TestParseTimelineD299302:
    """D299302 is alwu's accepted patch. Expected timeline (from inspection):
    - alwu created           Fri May 8, 2026 7:43 AM   (local)
    - alwu added child       Fri May 8, 2026 7:44 AM
    - phab-bot published     Fri May 8, 2026 7:44 AM
    - alwu removed reviewer  Fri May 8, 2026 7:44 AM
    - alwu added reviewer    Fri May 8, 2026 6:24 PM
    - padenot accepted       Mon May 11, 2026 3:06 PM
    - padenot commented      Mon May 11, 2026 3:09 PM
    - alwu commented         Mon May 11, 2026 6:38 PM
    - alwu updated diff      Mon May 11, 2026 9:24 PM

    The print-only spans give precise UTC: 2026-05-11 15:06:17 (UTC+0)
    for the accept.
    """

    def test_first_event_is_creation_by_author(self):
        events = _events()
        assert events[0].action == "create"
        assert events[0].actor == "alwu"

    def test_accept_event_present(self):
        events = _events()
        accepts = [e for e in events if e.action == "accept"]
        assert len(accepts) == 1
        assert accepts[0].actor == "padenot"
        # UTC timestamp from the print-only span:
        assert accepts[0].timestamp == datetime(
            2026, 5, 11, 15, 6, 17, tzinfo=timezone.utc
        )

    def test_actor_handles_extracted(self):
        actors = {e.actor for e in _events()}
        assert "alwu" in actors
        assert "padenot" in actors
        assert "phab-bot" in actors

    def test_action_types_include_create_accept_comment_update(self):
        actions = {e.action for e in _events()}
        assert "create" in actions
        assert "accept" in actions
        assert "comment" in actions
        assert "update-diff" in actions
        assert "add-reviewer" in actions
        assert "remove-reviewer" in actions

    def test_phab_bot_publish_recognized(self):
        events = _events()
        publishes = [e for e in events if e.action == "publish"]
        assert len(publishes) >= 1
        assert publishes[0].actor == "phab-bot"

    def test_add_reviewer_target_extracted(self):
        events = _events()
        adds = [e for e in events if e.action == "add-reviewer"]
        # D299302 has at least two `add-reviewer` events, both targeting
        # `media-playback-reviewers` (Herald auto-add + alwu re-add).
        assert len(adds) >= 2
        for e in adds:
            assert e.target == "media-playback-reviewers", (
                f"unexpected target {e.target!r} for add-reviewer at {e.timestamp}"
            )

    def test_remove_reviewer_target_extracted(self):
        events = _events()
        removes = [e for e in events if e.action == "remove-reviewer"]
        assert len(removes) >= 1
        assert removes[0].target == "media-playback-reviewers"

    def test_extract_author_handle(self):
        html = _FIXTURE.read_text(encoding="utf-8")
        assert extract_author_handle(html) == "alwu"

    def test_non_reviewer_events_have_no_target(self):
        events = _events()
        for e in events:
            if e.action not in ("add-reviewer", "remove-reviewer"):
                assert e.target is None, (
                    f"unexpected target {e.target!r} on action {e.action}"
                )


class TestFirstMemberReviewAction:
    MEMBERS = frozenset({"padenot", "alwu", "kinetik"})

    def test_picks_first_member_comment_or_accept(self):
        events = _events()
        first = first_member_review_action(
            events,
            members=self.MEMBERS,
            author="alwu",  # alwu is the author here
        )
        # First member action excluding the author: padenot accepted.
        assert first is not None
        assert first.actor == "padenot"
        assert first.action == "accept"

    def test_skips_author_actions(self):
        # If padenot were the author, the next member's action wins.
        events = _events()
        first = first_member_review_action(
            events,
            members=self.MEMBERS,
            author="padenot",
        )
        # No other member commented before alwu (the original author).
        # Both padenot's and alwu's were filtered (author=padenot skips
        # padenot; alwu is also a member, so alwu's later comment wins).
        assert first is not None
        assert first.actor == "alwu"

    def test_skips_non_review_actions(self):
        # 'create', 'add-reviewer', 'remove-reviewer', 'update-diff',
        # 'publish' should never count as a review action.
        events = _events()
        first = first_member_review_action(
            events,
            members=self.MEMBERS,
            author="someone-else",
        )
        assert first is not None
        assert first.action in {"accept", "comment", "request-changes", "reject"}

    def test_returns_none_when_no_member_reviewed(self):
        events = _events()
        first = first_member_review_action(
            events,
            members=frozenset({"kinetik"}),  # kinetik never touched this rev
            author="someone-else",
        )
        assert first is None

    def test_bot_actor_skipped(self):
        events = _events()
        # phab-bot's "published" event should never be the result.
        first = first_member_review_action(
            events,
            members=self.MEMBERS | frozenset({"phab-bot"}),
            author="someone-else",
        )
        # Result should still be padenot's accept, not phab-bot's publish.
        assert first is not None
        assert first.actor != "phab-bot"


# Transaction markup trimmed from a real landed revision (D307894).
_SHELL = ('<div class="phui-timeline-shell" '
          'data-sigil="transaction anchor-container">')
_LANDED_CHUNK = (
    _SHELL +
    '<div class="phui-timeline-title">This revision was landed with ongoing '
    'or failed builds.<span class="phui-timeline-extra"><a href="#1">'
    '<span class="print-only" aria-hidden="true">2026-08-10 19:40:16 (UTC+0)'
    '</span></a></span></div><div class="phui-timeline-title">Closed by commit '
    '<a href="/rFIREFOXAUTOLAND2bf1683ce56e" class="phui-handle">'
    'rFIREFOXAUTOLAND2bf1683ce56e: Bug 2047802 - test.</a> (authored by '
    '<a href="/p/jolin/" class="phui-handle phui-link-person">jolin</a>).'
    '</div><div class="phui-timeline-title"><a href="/p/jolin/" '
    'class="phui-handle phui-link-person" data-sigil="hovercard" >jolin</a> '
    'added a commit: <a href="/rX" class="phui-handle">rX</a>.</div>'
)


def _title(actor: str | None, verb: str, ts: str | None = None) -> str:
    who = ("" if actor is None else
           f'<a href="/p/{actor}/" class="phui-handle phui-link-person" '
           f'data-sigil="hovercard" >{actor}</a> ')
    stamp = ("" if ts is None else
             '<span class="phui-timeline-extra"><a href="#1">'
             f'<span class="print-only" aria-hidden="true">{ts} (UTC+0)'
             '</span></a></span>')
    return ('<div class="phui-timeline-title phui-timeline-title-with-icon">'
            f'{who}{verb}{stamp}</div>')


class TestLandingAndPlannedChanges:
    def test_closed_by_commit_becomes_close_event(self):
        events = parse_timeline("<html>" + _LANDED_CHUNK)
        assert [e.action for e in events] == ["other", "close", "other"]
        close = events[1]
        assert close.actor == ""
        assert close.timestamp == datetime(2026, 8, 10, 19, 40, 16,
                                           tzinfo=timezone.utc)
        # "jolin added a commit" keeps its actor.
        assert events[2].actor == "jolin"

    def test_planned_changes_is_its_own_action(self):
        html = "<html>" + _SHELL + _title(
            "jolin", "planned changes to this revision.", "2026-08-01 10:00:00")
        [ev] = parse_timeline(html)
        assert (ev.actor, ev.action) == ("jolin", "plan-changes")

    def test_every_title_in_a_group_is_an_event(self):
        """Shape of D292688: "created this revision" is the second
        title of a group, after "planned changes"; both share the
        group's timestamp. Only the first title used to be read."""
        html = "<html>" + _SHELL + _title(
            "masayuki", "planned changes to this revision.",
            "2026-04-08 06:25:24") + _title(
            "masayuki", "created this revision.") + _title(
            "Herald", 'added a reviewer: <a href="/tag/media-playback-reviewers/" '
            'class="phui-handle">media-playback-reviewers</a>.')
        events = parse_timeline(html)
        assert [e.action for e in events] == [
            "plan-changes", "create", "add-reviewer"]
        assert events[2].target == "media-playback-reviewers"
        assert len({e.timestamp for e in events}) == 1


class TestMultiReviewerTitles:
    """Forms seen on D208060: several reviewers in one transaction."""

    def _events(self, verb):
        return parse_timeline("<html>" + _SHELL + _title(
            "emilio", verb, "2026-03-01 10:00:00"))

    def test_added_reviewers_list(self):
        events = self._events(
            'added reviewers: <a class="phui-handle" href="/p/peterv/">peterv</a>'
            ', <a class="phui-handle" href="/p/farre/">farre</a>, '
            '<a class="phui-handle" href="/tag/dom-core-reviewers/">'
            'dom-core-reviewers</a>.')
        assert [(e.action, e.target) for e in events] == [
            ("add-reviewer", "peterv"), ("add-reviewer", "farre"),
            ("add-reviewer", "dom-core-reviewers")]
        assert all(e.actor == "emilio" for e in events)

    def test_edited_reviewers_added_and_removed(self):
        events = self._events(
            'edited reviewers, added: <a class="phui-handle">mconley</a>; '
            'removed: <a class="phui-handle">tabbrowser-reviewers</a>, '
            '<a class="phui-handle">david.turner</a> .'
            ' Jun 10 2024, 3:34 PM')
        assert [(e.action, e.target) for e in events] == [
            ("add-reviewer", "mconley"),
            ("remove-reviewer", "tabbrowser-reviewers"),
            ("remove-reviewer", "david.turner")]

    def test_edited_reviewers_removed_only(self):
        events = self._events(
            'edited reviewers, removed: <a class="phui-handle">'
            'media-playback-reviewers</a>.')
        assert [(e.action, e.target) for e in events] == [
            ("remove-reviewer", "media-playback-reviewers")]

    def test_single_reviewer_form_unchanged(self):
        events = self._events(
            'added a reviewer: <a class="phui-handle">media-playback-reviewers'
            '</a>. · View Herald Transcript')
        assert [(e.action, e.target) for e in events] == [
            ("add-reviewer", "media-playback-reviewers")]
