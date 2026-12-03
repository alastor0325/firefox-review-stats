#!/usr/bin/env python3
"""Fetch + parse Phab revision timelines for every in-scope commit.

Per-revision raw event data is committed under `raw_data/D<N>.json` so it
stays around for future analyses (the Conduit API rate-limits make
re-fetching painful, and the timeline data is already public on
phabricator.services.mozilla.com).

This script writes:
  * raw_data/D<N>.json           — one per revision
  * raw_data/_failures.json      — list of D-numbers whose fetch/parse failed
  * data_phab.json               — aggregated wait-time data for the report
"""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from reviewstats.github_commits import fetch_commits
from reviewstats.members import MEMBER_IDS
from reviewstats.metrics import iso_week
from reviewstats.teams import PLAYBACK_TEAM, TEAMS
from reviewstats.affiliation import mozilla_handles
from reviewstats.patch_list import build_patch_list
from reviewstats.phab_html import (
    PARSER_VERSION,
    TERMINAL_STATUSES,
    bulk_fetch_async,
    events_from_raw,
    extract_status,
    is_login_page,
    extract_author_handle,
    first_member_review_action,
    first_review_action,
    parse_timeline,
)
from reviewstats.phab_search import build_search_url, fetch_search_results
from reviewstats.review_requests import (
    build_request_trend,
    is_unresolved,
    period_first_weeks,
    week_snapshots,
)
from reviewstats.wait_time import (
    aggregate_wait_times,
    filter_wait_revisions_within,
    member_authored_wait_revisions,
)


# Same months-back keys as report.TEAM_VIEW_WINDOWS so the period
# toggle's 1-Month / 3-Month / 6-Month buttons line up between DATA
# (git-side) and PHAB_DATA (Phab-side).
_PHAB_WINDOWS = {"1m": 1, "3m": 3, "6m": 6}
_DAYS_PER_MONTH = 30


# Path / excludes flow from the team registry — see analyze_git.py
# for the same pattern. Adding a second team is a config-only change.
_DEFAULT_TEAM = PLAYBACK_TEAM
_DEFAULT_REPO = "mozilla-firefox/firefox"
_DEFAULT_MONTHS = 6
_OUT_DIR = Path(__file__).resolve().parent
_RAW_DIR = _OUT_DIR / "raw_data"
_HTML_CACHE_DIR = _OUT_DIR / ".phab_html_cache"
_FAILURES_PATH = _RAW_DIR / "_failures.json"
# Revisions created before the window but still in needs-review are
# pending inside it. Older than this, they are treated as dead.
_OPEN_LOOKBACK_DAYS = 365
# Requests created shortly before the window are still pending in its
# first weeks; without this lead-in those weeks would read near zero.
_REQUEST_LEAD_IN_DAYS = 30


def _raw_path(d_number: str) -> Path:
    return _RAW_DIR / f"{d_number}.json"


def _html_cache_path(d_number: str) -> Path:
    return _HTML_CACHE_DIR / f"{d_number}.html"


def select_fetch_targets(
    d_numbers: list[str],
    *,
    raw_dir: Path,
    html_cache_dir: Path,
    force: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    """Split `d_numbers` into (skip, from_cache, to_fetch).

    * skip       — `raw_data/D<n>.json` already exists; do nothing.
    * from_cache — raw missing, or written by an older parser
                   (`PARSER_VERSION`), and `.phab_html_cache/D<n>.html`
                   exists; re-parse without hitting the network.
    * to_fetch   — raw missing and no cached page; need a Playwright fetch.

    An outdated raw entry with no cached page is skipped: the network
    is not paid for a parser upgrade.

    With `force=True`, the raw-data check is bypassed so every D-number
    becomes a fetch (or HTML-cached re-parse) candidate. This is the
    function that guarantees weekly refreshes don't re-pay the cost of
    revisions we already have.
    """
    skip: list[str] = []
    from_cache: list[str] = []
    to_fetch: list[str] = []
    for d in d_numbers:
        raw_path = raw_dir / f"{d}.json"
        cached = (html_cache_dir / f"{d}.html").exists()
        if raw_path.exists() and not force:
            if cached and _raw_version(raw_path) < PARSER_VERSION:
                from_cache.append(d)
            else:
                skip.append(d)
        elif cached:
            from_cache.append(d)
        else:
            to_fetch.append(d)
    return skip, from_cache, to_fetch


def _raw_version(path: Path) -> int:
    try:
        return int(json.loads(path.read_text(encoding="utf-8"))
                   .get("parser_version", 1))
    except Exception:
        return 1


def is_open_revision(raw: dict | None) -> bool:
    """Whether a stored revision may still change: it was fetched in a
    non-terminal state and hadn't landed yet. Entries from before status
    was recorded, restricted ones, and ones whose timeline already shows
    the landing (a backed-out revision can stay "Needs Revision") are
    treated as final, so they aren't refetched every week."""
    if raw is None or raw.get("restricted"):
        return False
    if any(e.get("action") == "close" for e in raw.get("events", [])):
        return False
    status = raw.get("status")
    return status is not None and status not in TERMINAL_STATUSES


def _load_existing(d_number: str) -> dict | None:
    path = _raw_path(d_number)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def parse_html_to_raw(html: str, d_number: str) -> dict:
    """Parse a Phab revision page into a team-agnostic dict.

    The returned shape is what we persist to raw_data/D<n>.json so
    the same file is reusable for any team that has this revision
    in scope. Team-specific metrics (queue anchor, first-member
    actions) are NOT included here — they're recomputed at
    aggregation time by `compute_team_metrics`.

    Fields are intentionally limited to:
      * d_number / author / created_at / events
      * status (header state, e.g. "Needs Review"), restricted (the
        anonymous fetch got the Login page), parser_version
      * time_to_react_seconds, time_to_accept_seconds — the
        "first ANY non-author non-bot" anchor, which doesn't
        depend on which team is asking.
    """
    events = parse_timeline(html)
    create = next((e for e in events if e.action == "create"), None)
    author = extract_author_handle(html) or (create.actor if create else None)
    created_at = create.timestamp if create else None

    first_any_react = first_review_action(events, author=author)
    first_any_accept = first_review_action(events, author=author, action="accept")
    time_to_react_seconds = (
        int((first_any_react.timestamp - created_at).total_seconds())
        if (first_any_react and created_at)
        else None
    )
    time_to_accept_seconds = (
        int((first_any_accept.timestamp - created_at).total_seconds())
        if (first_any_accept and created_at)
        else None
    )

    return {
        "d_number": d_number,
        "parser_version": PARSER_VERSION,
        "status": extract_status(html),
        "restricted": is_login_page(html),
        "author": author,
        "created_at": created_at.isoformat() if created_at else None,
        "events": [
            {
                "ts": e.timestamp.isoformat(),
                "actor": e.actor,
                "action": e.action,
                **({"target": e.target} if e.target else {}),
            }
            for e in events
        ],
        "time_to_react_seconds": time_to_react_seconds,
        "time_to_accept_seconds": time_to_accept_seconds,
    }


def compute_team_metrics(raw: dict, *, group: str, members: frozenset[str]) -> dict:
    """Derive team-specific metrics from a team-agnostic raw entry.

    Returns the dict shape that the wait-time aggregator + Wait Queue
    builders consume — `queue_added_at`, `queue_seconds`,
    `queue_to_accept_seconds`, `first_member_review`, `first_member_accept`.

    Called per (revision, team) at aggregation time; the result is
    NOT persisted, so adding/removing a team or editing its roster
    only requires recomputing in memory, never refetching from Phab.
    """
    author = raw.get("author")
    created_at_iso = raw.get("created_at")
    created_at = (
        datetime.fromisoformat(created_at_iso) if created_at_iso else None
    )
    events = events_from_raw(raw)
    first = first_member_review_action(events, members=members, author=author)
    wait_seconds = (
        int((first.timestamp - created_at).total_seconds())
        if (first and created_at)
        else None
    )
    first_accept = None
    for e in events:
        if (
            e.action == "accept"
            and e.actor != author
            and e.actor in members
        ):
            first_accept = e
            break
    queue_added_at = None
    queue_seconds = None
    queue_to_accept_seconds = None
    if first:
        for e in events:
            if e.timestamp > first.timestamp:
                break
            if e.action == "add-reviewer" and e.target == group:
                queue_added_at = e.timestamp
        if queue_added_at:
            queue_seconds = int(
                (first.timestamp - queue_added_at).total_seconds()
            )
            if first_accept:
                queue_to_accept_seconds = int(
                    (first_accept.timestamp - queue_added_at).total_seconds()
                )
    return {
        "queue_added_at": (
            queue_added_at.isoformat() if queue_added_at else None
        ),
        "queue_seconds": queue_seconds,
        "queue_to_accept_seconds": queue_to_accept_seconds,
        "first_member_accept": (
            {
                "actor": first_accept.actor,
                "ts": first_accept.timestamp.isoformat(),
            }
            if first_accept
            else None
        ),
        "first_member_review": (
            {
                "actor": first.actor,
                "action": first.action,
                "ts": first.timestamp.isoformat(),
                "wait_seconds": wait_seconds,
            }
            if first
            else None
        ),
    }


def _process_html(html: str, d_number: str, *, group: str, members: frozenset[str]) -> dict:
    """Backwards-compatible combiner — returns the full per-revision
    dict (agnostic + team-specific) for the supplied team. Kept so
    on-disk raw_data files written before the M9 split don't have to
    be regenerated; new writes use `parse_html_to_raw` directly.
    """
    raw = parse_html_to_raw(html, d_number)
    team_metrics = compute_team_metrics(raw, group=group, members=members)
    return {**raw, **team_metrics}


def _store_raw(d: str, html: str, failures: dict[str, str]) -> None:
    try:
        payload = parse_html_to_raw(html, d)
        _raw_path(d).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as e:
        failures[d] = f"{type(e).__name__}: {e}"


def _reparse_from_cache(
    d_numbers: list[str], failures: dict[str, str], *, label: str,
) -> None:
    for d in d_numbers:
        try:
            html = _html_cache_path(d).read_text(encoding="utf-8")
        except Exception as e:
            failures[d] = f"{type(e).__name__}: {e}"
            continue
        _store_raw(d, html, failures)
    if d_numbers:
        print(f"[{label}] Re-parsed {len(d_numbers)} from cached HTML.")


def _fetch_and_store(
    d_numbers: list[str],
    failures: dict[str, str],
    *,
    concurrency: int,
    label: str,
) -> None:
    """Fetch pages via Playwright, refreshing the HTML cache and raw_data."""
    if not d_numbers:
        return
    i = failed = 0

    def on_each(d: str, result) -> None:
        nonlocal i, failed
        i += 1
        before = len(failures)
        if isinstance(result, Exception):
            failures[d] = f"{type(result).__name__}: {result}"
        else:
            _HTML_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _html_cache_path(d).write_text(result, encoding="utf-8")
            _store_raw(d, result, failures)
        failed += len(failures) > before
        if i % 25 == 0 or i == len(d_numbers):
            print(
                f"[{label}]   {i}/{len(d_numbers)}  "
                f"(ok={i - failed}, fail={failed})"
            )

    asyncio.run(
        bulk_fetch_async(d_numbers, concurrency=concurrency, on_each=on_each)
    )


def _sync_raws(
    d_numbers: list[str],
    failures: dict[str, str],
    *,
    concurrency: int,
    label: str,
    needs_refresh: Callable[[dict | None], bool],
    force: bool = False,
) -> None:
    """Bring raw_data up to date for `d_numbers`.

    Missing or outdated entries are re-parsed from the HTML cache, or
    fetched when there is none. Then every entry `needs_refresh` flags
    (its stored page can be stale) is refetched.
    """
    _skip, from_cache, to_fetch = select_fetch_targets(
        d_numbers, raw_dir=_RAW_DIR, html_cache_dir=_HTML_CACHE_DIR,
        force=force,
    )
    print(
        f"[{label}] Total {len(d_numbers)} revisions.  "
        f"Re-parse from cached HTML: {len(from_cache)}.  "
        f"Fetch via Playwright: {len(to_fetch)}."
    )
    _reparse_from_cache(from_cache, failures, label=label)
    fetching = set(to_fetch)
    refresh = [
        d for d in d_numbers
        if d not in fetching and needs_refresh(_load_existing(d))
    ]
    if refresh:
        print(f"[{label}] Refetch possibly stale: {len(refresh)}.")
    _fetch_and_store(
        to_fetch + refresh, failures, concurrency=concurrency, label=label,
    )


def request_search_urls(
    group_phid: str, *, window_start: datetime, now: datetime,
) -> list[str]:
    """Searches that together list a group's review requests: every
    revision created in the window plus a short lead-in (any status),
    and older ones still in needs-review, pending during the window."""
    lead_in = int(
        (window_start - timedelta(days=_REQUEST_LEAD_IN_DAYS)).timestamp()
    )
    return [
        build_search_url(group_phid, created_start=lead_in),
        build_search_url(
            group_phid,
            created_start=int(
                (now - timedelta(days=_OPEN_LOOKBACK_DAYS)).timestamp()
            ),
            created_end=lead_in,
            statuses=("needs-review",),
        ),
    ]


def request_link_urls(
    group_phid: str, *, window_start: datetime, now: datetime,
) -> dict[str, str]:
    """Searches the charts link to on Phab: the group's revisions in
    needs-review now, and those created since each period's first week."""
    weeks = [w for w, _ in week_snapshots(window_start=window_start, now=now)]
    urls = {"needs_review": build_search_url(
        group_phid, statuses=("needs-review",))}
    for period, week in period_first_weeks(weeks).items():
        year, num = map(int, week.split("-W"))
        monday = datetime.fromisocalendar(year, num, 1).replace(
            tzinfo=timezone.utc)
        urls[f"created_{period}"] = build_search_url(
            group_phid, created_start=int(monday.timestamp()))
    return urls


def _request_trend_for_team(
    team,
    *,
    window_start: datetime,
    now: datetime,
    concurrency: int,
    failures: dict[str, str],
) -> dict | None:
    """Fetch every revision the team's group was asked to review (all
    authors, landed or not) and build the weekly request trend.

    Revisions still waiting at their last fetch are refetched, since
    their cached timeline can't show a response that came later.
    """
    link_urls = request_link_urls(
        team.group_phid, window_start=window_start, now=now)
    try:
        d_numbers, saved = fetch_search_results(
            request_search_urls(
                team.group_phid, window_start=window_start, now=now),
            link_urls=list(link_urls.values()),
        )
    except Exception as e:
        print(f"[{team.slug}] Request search failed, skipping trend: {e}")
        return None
    print(f"[{team.slug}] Review requests: {len(d_numbers)}.")
    _sync_raws(
        d_numbers, failures, concurrency=concurrency, label=team.slug,
        needs_refresh=lambda raw: is_unresolved(raw, group=team.group),
    )
    raws = [r for d in d_numbers if (r := _load_existing(d)) is not None]
    trend = build_request_trend(
        raws,
        group=team.group,
        members=frozenset(team.members),
        mozilla=mozilla_handles(TEAMS.values()),
        window_start=window_start,
        now=now,
    )
    trend["n_fetch_failures"] = sum(1 for d in d_numbers if d in failures)
    trend["phab_links"] = {k: u for k, u in zip(link_urls, saved) if u}
    external = sorted({
        a for row in trend["new_requests"] for a in row["external_authors"]
    })
    print(
        f"[{team.slug}] Authors counted as external ({len(external)}); add "
        f"Mozilla staff to reviewstats/affiliation.py: {', '.join(external)}"
    )
    return trend


def _pct(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def _analyze_for_team(
    team,
    *,
    repo: str,
    since: str,
    concurrency: int,
    force: bool,
    failures: dict[str, str],
) -> None:
    """Build one team's data_phab.json. raw_data + the HTML cache
    are shared across teams (keyed by D-number, team-agnostic), so
    if playback already fetched a revision the webrtc run reuses it
    without paying again.

    `failures` collects every team's failures for _failures.json; this
    team's counts (meta.partial, the trend's coverage note) only use
    its own, so one team's failed fetch doesn't mark another partial.
    """
    all_failures = failures
    failures = {}
    try:
        _analyze_team_body(team, repo=repo, since=since,
                           concurrency=concurrency, force=force,
                           failures=failures)
    finally:
        all_failures.update(failures)


def _analyze_team_body(
    team, *, repo: str, since: str, concurrency: int, force: bool,
    failures: dict[str, str],
) -> None:
    print(f"[{team.slug}] Fetching commits from {repo} since {since}...")
    commits = fetch_commits(
        repo=repo,
        paths=team.paths,
        since=since,
        exclude_paths=team.excludes,
    )
    commits_by_d = {
        c.differential_revision: c
        for c in commits
        if c.differential_revision
    }
    d_numbers = sorted(commits_by_d.keys())
    print(
        f"[{team.slug}] Found {len(d_numbers)} commits with "
        "Differential Revision links."
    )

    _RAW_DIR.mkdir(parents=True, exist_ok=True)
    # A landed commit whose revision was stored while still open (e.g.
    # fetched by the request trend) has a stale page: refetch it.
    _sync_raws(
        d_numbers, failures, concurrency=concurrency, label=team.slug,
        needs_refresh=is_open_revision, force=force,
    )

    # Per-team aggregation. Raw entries on disk are team-agnostic
    # (M9); we lift them into the legacy combined shape on the fly
    # for the wait_time + patch_list helpers, which still expect
    # queue_seconds / first_member_review keys.
    members = frozenset(team.members)

    def _load_with_team_metrics(d_number: str) -> dict | None:
        raw = _load_existing(d_number)
        if raw is None:
            return None
        team_metrics = compute_team_metrics(
            raw, group=team.group, members=members,
        )
        return {**raw, **team_metrics}

    per_revision = member_authored_wait_revisions(
        d_numbers, _load_with_team_metrics, commits_by_d, members=members,
    )

    per_author: dict[str, dict] = {}
    for d in d_numbers:
        raw = _load_existing(d)
        if raw is None:
            continue
        author = raw.get("author")
        if author not in members:
            continue
        bucket = per_author.setdefault(author, {
            "n_total": 0, "react_days": [], "accept_days": [],
        })
        bucket["n_total"] += 1
        if raw.get("time_to_react_seconds") is not None:
            bucket["react_days"].append(raw["time_to_react_seconds"] / 86400.0)
        if raw.get("time_to_accept_seconds") is not None:
            bucket["accept_days"].append(
                raw["time_to_accept_seconds"] / 86400.0
            )

    per_author_summary = {
        author: {
            "n_total": b["n_total"],
            "n_react": len(b["react_days"]),
            "n_accept": len(b["accept_days"]),
            "react_p50": _pct(b["react_days"], 50),
            "react_p75": _pct(b["react_days"], 75),
            "react_p90": _pct(b["react_days"], 90),
            "accept_p50": _pct(b["accept_days"], 50),
            "accept_p75": _pct(b["accept_days"], 75),
            "accept_p90": _pct(b["accept_days"], 90),
        }
        for author, b in per_author.items()
    }

    raw_entries_by_d: dict[str, dict] = {}
    for d in d_numbers:
        merged = _load_with_team_metrics(d)
        if merged is not None:
            raw_entries_by_d[d] = merged
    patch_rows = build_patch_list(
        raw_entries_by_d, commits_by_d, members=members,
    )

    aggregated = aggregate_wait_times(per_revision)
    aggregated["per_author"] = per_author_summary
    aggregated["patch_list"] = patch_rows

    # Windowed wait-time aggregates for the Team View period toggle.
    # The "6m" slot reuses the unfiltered aggregate so it matches the
    # top-level `n` / histogram / percentiles exactly — that aliasing
    # is what the legacy fallback path in the frontend relies on, and
    # narrowing it to a strict 180-day cap here would silently drop
    # revisions older than that from the 6-Month view.
    if commits:
        window_end = max(c.date for c in commits)
        window_start_6m = min(c.date for c in commits)
        team_windows: dict[str, dict] = {"6m": aggregate_wait_times(per_revision)}
        for key, months in _PHAB_WINDOWS.items():
            if key == "6m":
                continue
            sub_start = max(
                window_start_6m,
                window_end - timedelta(days=_DAYS_PER_MONTH * months),
            )
            sub_revs = filter_wait_revisions_within(
                per_revision, window_start=sub_start, window_end=window_end,
            )
            team_windows[key] = aggregate_wait_times(sub_revs)
        aggregated["team_windows"] = team_windows

    if team.group_phid:
        trend = _request_trend_for_team(
            team,
            window_start=datetime.fromisoformat(since.replace("Z", "+00:00")),
            now=datetime.now(timezone.utc),
            concurrency=concurrency,
            failures=failures,
        )
        if trend is not None:
            aggregated["request_trend"] = trend

    aggregated["meta"] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_commits": len(commits),
        "n_with_revision": len(d_numbers),
        "n_with_wait_time": aggregated["n"],
        "n_failures": len(failures),
        "partial": bool(failures),
    }

    team_dir = _OUT_DIR / team.slug
    team_dir.mkdir(parents=True, exist_ok=True)
    out_path = team_dir / "data_phab.json"
    out_path.write_text(
        json.dumps(aggregated, indent=2, default=str), encoding="utf-8"
    )
    print(
        f"[{team.slug}] Wrote {out_path.relative_to(_OUT_DIR)}  "
        f"(n={aggregated['n']}, failures={len(failures)}, "
        f"partial={aggregated['meta']['partial']})"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        default=_DEFAULT_REPO,
        help='GitHub repo "owner/name" (default: mozilla-firefox/firefox).',
    )
    parser.add_argument(
        "--months",
        type=int,
        default=_DEFAULT_MONTHS,
        help="Window size in months back from today.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Concurrent in-flight Playwright fetches.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch even revisions that already have raw_data entries.",
    )
    args = parser.parse_args()

    since = (
        datetime.now(timezone.utc) - timedelta(days=30 * args.months)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    failures: dict[str, str] = {}
    for team in TEAMS.values():
        _analyze_for_team(
            team,
            repo=args.repo,
            since=since,
            concurrency=args.concurrency,
            force=args.force,
            failures=failures,
        )

    if failures:
        _FAILURES_PATH.write_text(
            json.dumps(failures, indent=2), encoding="utf-8"
        )
    elif _FAILURES_PATH.exists():
        _FAILURES_PATH.unlink()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
