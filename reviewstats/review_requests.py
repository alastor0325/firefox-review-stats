"""Weekly review-request trend for one Phab review group.

Input: raw revision entries (`raw_data/D<n>.json` shape) for every
revision the group was asked to review, from any author, landed or
not. Two weekly series come out of it:

* `pending` — at the end of each ISO week, how many requests are still
  waiting for a first review. Split two ways: not-overdue vs overdue
  (waiting `OVERDUE_DAYS` or more), and by author origin.
* `new_requests` — requests per week of revision creation, split by
  author origin: team member, other Mozilla, external contributor.

A request starts when the group is added as a reviewer, or at revision
creation if the group was there from the start (Herald / moz-phab add
it in the create transaction, so no separate event is rendered). It is
waiting until the first of these, which make it final:

* a review action (comment / accept / request-changes / reject) by
  any reviewer other than the author, bots excluded. This is the same
  first reaction as the Wait Queue's "time to react": once anyone has
  reviewed, the patch is no longer waiting for a first review,
* abandon or landing,
* removal of the group as a reviewer.

"Planned changes" pauses the wait (the patch is back with the author)
and "requested review" resumes it, so a request is a list of waiting
segments. A moz-phab draft is created in "changes planned" and starts
waiting when review is requested. Age is counted from the start of the
current segment. A revision reopened after an abandon is not counted.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Mapping

from reviewstats.metrics import iso_week
from reviewstats.phab_html import (
    PARSER_VERSION,
    events_from_raw,
    first_review_action,
)


OVERDUE_DAYS = 7
# Trailing ISO weeks each period view draws (None = the whole window);
# 13 and 5 weeks cover the 90 and 30 days of the 3m / 1m Phab windows.
PERIOD_WEEKS = {"6m": None, "3m": 13, "1m": 5}
_FINAL_ACTIONS = frozenset({"abandon", "close"})


@dataclass(frozen=True)
class RequestInterval:
    d_number: str
    author: str | None
    created_at: datetime
    # Waiting spans in order; only the last may be open (None = still
    # waiting at the last fetch).
    segments: tuple[tuple[datetime, datetime | None], ...]
    # Answered, abandoned, landed or group removed: later events can't
    # change it. A paused request is not final; it can be re-requested.
    final: bool


def request_interval(raw: Mapping, *, group: str) -> RequestInterval | None:
    """Waiting interval of one revision, or None without a creation time."""
    created_iso = raw.get("created_at")
    if not created_iso:
        return None
    created_at = datetime.fromisoformat(created_iso)
    author = raw.get("author")
    events = events_from_raw(raw)
    start = next(
        (e.timestamp for e in events
         if e.action == "add-reviewer" and e.target == group),
        created_at,
    )
    segments: list[tuple[datetime, datetime | None]] = []
    waiting_since: datetime | None = start
    final = False
    for e in events:
        if e.timestamp < start:
            continue
        ends = (
            first_review_action([e], author=author) is not None
            or e.action in _FINAL_ACTIONS
            or (e.action == "remove-reviewer" and e.target == group)
        )
        if ends or e.action == "plan-changes":
            if waiting_since is not None and e.timestamp > waiting_since:
                segments.append((waiting_since, e.timestamp))
            waiting_since = None
            if ends:
                final = True
                break
        elif e.action == "request-review" and waiting_since is None:
            waiting_since = e.timestamp
    if waiting_since is not None:
        segments.append((waiting_since, None))
    return RequestInterval(
        d_number=raw.get("d_number", ""),
        author=author,
        created_at=created_at,
        segments=tuple(segments),
        final=final,
    )


def is_unresolved(raw: Mapping | None, *, group: str) -> bool:
    """Whether a cached raw entry must be refetched.

    Once a request has ended, later timeline events cannot change its
    interval, so only missing or still-waiting entries are refetched.
    A restricted entry (Login page) or one without a creation time can
    never produce an interval, so refetching it every week is wasted.
    An entry from an older parser without a creation time is refetched
    once: it is either a Login page saved before `restricted` existed,
    or a create event the old parser dropped.
    """
    if raw is None:
        return True
    if raw.get("restricted"):
        return False
    if (not raw.get("created_at")
            and raw.get("parser_version", 1) < PARSER_VERSION):
        return True
    iv = request_interval(raw, group=group)
    return iv is not None and not iv.final


def classify_author(
    author: str | None, *, members: frozenset[str], mozilla: frozenset[str],
) -> str:
    """'team', 'mozilla' or 'external'. Unknown handles are external."""
    if author in members:
        return "team"
    if author in mozilla:
        return "mozilla"
    return "external"


def week_snapshots(
    *, window_start: datetime, now: datetime,
) -> list[tuple[str, datetime]]:
    """`(iso_week, snapshot_time)` for each ISO week in the window.

    The snapshot is the end of the week (Monday 00:00 UTC of the next
    week). The current, partial week is snapshotted at `now`.
    """
    monday = (window_start - timedelta(days=window_start.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    out: list[tuple[str, datetime]] = []
    while monday <= now:
        week_end = monday + timedelta(days=7)
        out.append((iso_week(monday), min(week_end, now)))
        monday = week_end
    return out


def period_first_weeks(weeks: list[str]) -> dict[str, str]:
    """First ISO week each period view draws, from the trend's weeks."""
    return {p: (weeks[-n:] if n else weeks)[0] for p, n in PERIOD_WEEKS.items()}


def pending_by_week(
    intervals: Iterable[RequestInterval],
    snapshots: list[tuple[str, datetime]],
    *,
    members: frozenset[str],
    mozilla: frozenset[str],
) -> list[dict]:
    """Pending requests at each snapshot, split by age and by origin."""
    intervals = list(intervals)
    limit = timedelta(days=OVERDUE_DAYS)
    rows: list[dict] = []
    for week, t in snapshots:
        not_overdue = overdue = 0
        origins = {"team": 0, "mozilla": 0, "external": 0}
        for iv in intervals:
            seg_start = next(
                (a for a, b in iv.segments if a <= t and (b is None or b > t)),
                None,
            )
            if seg_start is None:
                continue
            origins[classify_author(
                iv.author, members=members, mozilla=mozilla)] += 1
            if t - seg_start >= limit:
                overdue += 1
            else:
                not_overdue += 1
        rows.append({
            "week": week,
            "not_overdue": not_overdue,
            "overdue": overdue,
            **origins,
        })
    return rows


def new_requests_by_week(
    intervals: Iterable[RequestInterval],
    weeks: list[str],
    *,
    members: frozenset[str],
    mozilla: frozenset[str],
) -> list[dict]:
    """New requests per creation week, split by author origin."""
    rows = {
        w: {"week": w, "team": 0, "mozilla": 0, "external": 0,
            "external_authors": set()}
        for w in weeks
    }
    for iv in intervals:
        row = rows.get(iso_week(iv.created_at))
        if row is None:
            continue
        origin = classify_author(iv.author, members=members, mozilla=mozilla)
        row[origin] += 1
        if origin == "external" and iv.author:
            row["external_authors"].add(iv.author)
    return [
        {**row, "external_authors": sorted(row["external_authors"])}
        for row in rows.values()
    ]


def build_request_trend(
    raws: Iterable[Mapping],
    *,
    group: str,
    members: frozenset[str],
    mozilla: frozenset[str],
    window_start: datetime,
    now: datetime,
) -> dict:
    """The `request_trend` block written to data_phab.json.

    Not counted: `n_restricted` security revisions (anonymous fetches
    get the Login page) and `n_skipped` revisions whose creation event
    has paged off the rendered timeline.
    """
    intervals: list[RequestInterval] = []
    restricted = skipped = 0
    for raw in raws:
        if raw.get("restricted"):
            restricted += 1
            continue
        iv = request_interval(raw, group=group)
        if iv is None:
            skipped += 1
        else:
            intervals.append(iv)
    snapshots = week_snapshots(window_start=window_start, now=now)
    weeks = [w for w, _ in snapshots]
    return {
        "weeks": weeks,
        "overdue_days": OVERDUE_DAYS,
        "period_weeks": PERIOD_WEEKS,
        "n_requests": len(intervals),
        "n_restricted": restricted,
        "n_skipped": skipped,
        "pending": pending_by_week(
            intervals, snapshots, members=members, mozilla=mozilla,
        ),
        "new_requests": new_requests_by_week(
            intervals, weeks, members=members, mozilla=mozilla,
        ),
    }
