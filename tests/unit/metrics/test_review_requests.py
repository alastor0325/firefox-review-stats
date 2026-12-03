"""Tests for the review-request trend (pending/overdue + new requests)."""

from datetime import datetime, timedelta, timezone

from reviewstats.phab_html import PARSER_VERSION
from reviewstats.review_requests import (
    OVERDUE_DAYS,
    PERIOD_WEEKS,
    RequestInterval,
    build_request_trend,
    classify_author,
    is_unresolved,
    new_requests_by_week,
    period_first_weeks,
    pending_by_week,
    request_interval,
    week_snapshots,
)

GROUP = "media-playback-reviewers"
MEMBERS = frozenset({"alwu", "padenot"})


def _ts(day: int, hour: int = 12) -> str:
    # Day 1 = Mon 2026-06-01. ISO week 2026-W23.
    return datetime(2026, 6, day, hour, tzinfo=timezone.utc).isoformat()


def _dt(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 6, day, hour, tzinfo=timezone.utc)


def _raw(events, *, author="emilio", created=1, d="D1"):
    return {
        "d_number": d,
        "author": author,
        "created_at": _ts(created) if created is not None else None,
        "events": events,
    }


def _ev(day, actor, action, target=None, hour=12):
    e = {"ts": _ts(day, hour), "actor": actor, "action": action}
    if target:
        e["target"] = target
    return e


def _segs(iv):
    return [(a, b) for a, b in iv.segments]


class TestRequestInterval:
    def test_starts_at_creation_without_group_add_event(self):
        iv = request_interval(_raw([]), group=GROUP)
        assert _segs(iv) == [(_dt(1), None)]
        assert not iv.final

    def test_starts_at_first_group_add(self):
        raw = _raw([
            _ev(2, "emilio", "add-reviewer", "nical"),
            _ev(3, "emilio", "add-reviewer", GROUP),
            _ev(4, "emilio", "add-reviewer", GROUP),
        ])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(3), None)]

    def test_ends_at_first_non_author_review_action(self):
        raw = _raw([
            _ev(2, "emilio", "comment"),     # author
            _ev(3, "reviewbot", "comment"),  # bot
            _ev(3, "Herald", "comment"),     # bot
            _ev(4, "nical", "accept"),       # any reviewer, not only team
            _ev(5, "padenot", "comment"),
        ])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(1), _dt(4))]
        assert iv.final

    def test_author_member_does_not_end_own_request(self):
        raw = _raw([_ev(2, "alwu", "comment"), _ev(6, "padenot", "comment")],
                   author="alwu")  # author's own comments never count
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(1), _dt(6))]

    def test_responder_action_before_group_add_is_ignored(self):
        raw = _raw([
            _ev(2, "padenot", "comment"),
            _ev(3, "emilio", "add-reviewer", GROUP),
        ])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(3), None)]

    def test_ends_at_abandon_close_or_group_removal(self):
        for ev in (_ev(5, "emilio", "abandon"),
                   _ev(5, "", "close"),
                   _ev(5, "emilio", "remove-reviewer", GROUP)):
            iv = request_interval(_raw([ev]), group=GROUP)
            assert _segs(iv) == [(_dt(1), _dt(5))], ev
            assert iv.final, ev

    def test_removing_another_reviewer_does_not_end(self):
        raw = _raw([_ev(5, "emilio", "remove-reviewer", "nical")])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(1), None)]

    def test_draft_waits_from_request_review(self):
        """moz-phab drafts: "planned changes" shares the create
        transaction's timestamp, review is requested later."""
        raw = _raw([
            _ev(1, "emilio", "create"),
            _ev(1, "emilio", "plan-changes"),
            _ev(3, "emilio", "request-review"),
            _ev(6, "nical", "accept"),
        ])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(3), _dt(6))]

    def test_planned_changes_pauses_and_request_review_resumes(self):
        raw = _raw([
            _ev(4, "emilio", "plan-changes"),
            _ev(9, "emilio", "request-review"),
        ])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(1), _dt(4)), (_dt(9), None)]
        assert not iv.final

    def test_paused_request_is_not_final(self):
        """It can be re-requested later, so it must stay refetchable."""
        iv = request_interval(_raw([_ev(4, "emilio", "plan-changes")]),
                              group=GROUP)
        assert _segs(iv) == [(_dt(1), _dt(4))]
        assert not iv.final

    def test_review_while_paused_ends_it(self):
        raw = _raw([_ev(2, "emilio", "plan-changes"),
                    _ev(3, "nical", "comment")])
        iv = request_interval(raw, group=GROUP)
        assert _segs(iv) == [(_dt(1), _dt(2))]
        assert iv.final

    def test_missing_created_at_returns_none(self):
        assert request_interval(_raw([], created=None), group=GROUP) is None


class TestIsUnresolved:
    def test_missing_raw_is_unresolved(self):
        assert is_unresolved(None, group=GROUP)

    def test_pending_raw_is_unresolved(self):
        assert is_unresolved(_raw([]), group=GROUP)

    def test_answered_raw_is_final(self):
        raw = _raw([_ev(2, "padenot", "accept")])
        assert not is_unresolved(raw, group=GROUP)

    def test_raw_without_creation_is_not_refetched_forever(self):
        raw = {**_raw([], created=None), "parser_version": PARSER_VERSION}
        assert not is_unresolved(raw, group=GROUP)

    def test_legacy_raw_without_creation_is_refetched_once(self):
        assert is_unresolved(_raw([], created=None), group=GROUP)


    def test_restricted_raw_is_never_refetched(self):
        raw = {"d_number": "D1", "restricted": True, "author": None,
               "created_at": None, "events": []}
        assert not is_unresolved(raw, group=GROUP)


class TestClassifyAuthor:
    def test_order_team_then_mozilla_then_external(self):
        mozilla = frozenset({"emilio", "alwu"})
        assert classify_author("alwu", members=MEMBERS, mozilla=mozilla) == "team"
        assert classify_author("emilio", members=MEMBERS, mozilla=mozilla) == "mozilla"
        assert classify_author("canalun", members=MEMBERS, mozilla=mozilla) == "external"
        assert classify_author(None, members=MEMBERS, mozilla=mozilla) == "external"


class TestWeekSnapshots:
    def test_covers_each_iso_week_and_caps_last_at_now(self):
        weeks = week_snapshots(window_start=_dt(3), now=_dt(10, 6))
        assert [w for w, _ in weeks] == ["2026-W23", "2026-W24"]
        # Snapshot = Monday 00:00 of the following week.
        assert weeks[0][1] == datetime(2026, 6, 8, tzinfo=timezone.utc)
        assert weeks[1][1] == _dt(10, 6)


def _iv(d, start_day, end_day=None, author="emilio", created_day=None):
    return RequestInterval(
        d_number=d, author=author,
        created_at=_dt(created_day if created_day is not None else start_day),
        segments=((_dt(start_day),
                   _dt(end_day) if end_day is not None else None),),
        final=end_day is not None,
    )


class TestPendingByWeek:
    def test_splits_by_age_at_snapshot(self):
        snap = [("2026-W24", datetime(2026, 6, 15, tzinfo=timezone.utc))]
        ivs = [
            _iv("D1", 1),            # 13.5 d old, pending -> overdue
            _iv("D2", 10),           # 4.5 d old -> not overdue
            _iv("D3", 2, end_day=9), # answered before snapshot
            _iv("D4", 20),           # starts after snapshot
        ]
        [row] = pending_by_week(ivs, snap, members=MEMBERS,
                                mozilla=frozenset())
        assert row["week"] == "2026-W24"
        assert row["not_overdue"] == 1
        assert row["overdue"] == 1

    def test_exactly_overdue_days_counts_as_overdue(self):
        t = _dt(1) + timedelta(days=OVERDUE_DAYS)
        [row] = pending_by_week([_iv("D1", 1)], [("w", t)],
                                members=MEMBERS, mozilla=frozenset())
        assert (row["not_overdue"], row["overdue"]) == (0, 1)

    def test_end_at_snapshot_time_is_not_pending(self):
        [row] = pending_by_week([_iv("D1", 1, end_day=9)], [("w", _dt(9))],
                                members=MEMBERS, mozilla=frozenset())
        assert (row["not_overdue"], row["overdue"]) == (0, 0)


    def test_pending_is_also_split_by_author_origin(self):
        snap = [("w", _dt(20))]
        ivs = [_iv("D1", 1, author="alwu"), _iv("D2", 18, author="emilio"),
               _iv("D3", 19, author="canalun"), _iv("D4", 15, author="x")]
        [row] = pending_by_week(ivs, snap, members=MEMBERS,
                                mozilla=frozenset({"emilio"}))
        assert (row["team"], row["mozilla"], row["external"]) == (1, 1, 2)
        # Both splits partition the same pending set.
        assert row["team"] + row["mozilla"] + row["external"] == (
            row["not_overdue"] + row["overdue"])


    def test_age_counts_from_the_resumed_segment(self):
        iv = RequestInterval(
            d_number="D1", author="x", created_at=_dt(1),
            segments=((_dt(1), _dt(4)), (_dt(12), None)), final=False)
        on_pause, resumed = pending_by_week(
            [iv], [("a", _dt(8)), ("b", _dt(15))],
            members=MEMBERS, mozilla=frozenset())
        assert (on_pause["not_overdue"], on_pause["overdue"]) == (0, 0)
        # 3 days since the re-request, not 14 since creation.
        assert (resumed["not_overdue"], resumed["overdue"]) == (1, 0)


class TestNewRequestsByWeek:
    def test_buckets_by_creation_week_and_origin(self):
        weeks = ["2026-W23", "2026-W24"]
        ivs = [
            _iv("D1", 1, author="alwu"),
            _iv("D2", 2, author="emilio"),
            _iv("D3", 9, author="canalun"),
            # Group added in W24 but created in W23 -> counted in W23.
            _iv("D4", 9, author="canalun", created_day=3),
            _iv("D5", 1, author="x"),
        ]
        rows = new_requests_by_week(
            ivs, weeks, members=MEMBERS, mozilla=frozenset({"emilio"}),
        )
        assert rows[0] == {"week": "2026-W23", "team": 1,
                           "mozilla": 1, "external": 2,
                           "external_authors": ["canalun", "x"]}
        assert rows[1]["external"] == 1 and rows[1]["team"] == 0

    def test_weeks_outside_list_are_dropped(self):
        rows = new_requests_by_week([_iv("D1", 1)], ["2026-W30"],
                                    members=MEMBERS, mozilla=frozenset())
        assert (rows[0]["team"], rows[0]["mozilla"], rows[0]["external"]) == (0, 0, 0)


class TestBuildRequestTrend:
    def test_end_to_end_shape(self):
        raws = [
            _raw([_ev(3, "padenot", "accept")], d="D1", author="emilio"),
            _raw([], d="D2", author="canalun", created=2),
            _raw([], d="D3", created=None),
            {**_raw([], d="D4"), "restricted": True},
        ]
        out = build_request_trend(
            raws, group=GROUP, members=MEMBERS,
            mozilla=frozenset({"emilio"}),
            window_start=_dt(1), now=_dt(10),
        )
        assert out["weeks"] == ["2026-W23", "2026-W24"]
        assert out["overdue_days"] == OVERDUE_DAYS
        assert out["period_weeks"] == PERIOD_WEEKS
        assert out["n_requests"] == 2
        assert out["n_skipped"] == 1
        assert out["n_restricted"] == 1
        assert out["pending"][0]["not_overdue"] == 1   # D2 at W23 end
        assert out["pending"][1]["overdue"] == 1       # D2, 8 d at day 10
        assert out["new_requests"][0]["mozilla"] == 1
        assert out["new_requests"][0]["external"] == 1


class TestPeriodFirstWeeks:
    def test_each_period_starts_at_its_first_drawn_week(self):
        weeks = [f"2026-W{n}" for n in range(23, 50)]   # 27 weeks
        assert period_first_weeks(weeks) == {
            "6m": "2026-W23", "3m": "2026-W37", "1m": "2026-W45"}

    def test_a_short_window_starts_every_period_at_its_first_week(self):
        assert set(period_first_weeks(["2026-W47", "2026-W48"]).values()) == {
            "2026-W47"}
