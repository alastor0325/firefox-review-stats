"""Parse a Phabricator revision page's timeline.

Conduit (the JSON API) sits behind aggressive Varnish anti-abuse limits,
but the rendered revision page (`https://phabricator.services.mozilla.com/D<n>`)
is treated as normal browser traffic and ships the full timeline in
HTML — including the `accepted this revision` event that Conduit's
`transaction.search` exposes but the moz MCP server hides.

We parse it with regex because the HTML structure is stable and we want
zero external deps. The `print-only` span carries a precise UTC
timestamp per event (e.g. `2026-05-11 15:06:17 (UTC+0)`), so we don't
need to worry about the human-readable display strings.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable


HOST = "https://phabricator.services.mozilla.com"
_HOST = HOST
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
# Accounts whose comments are automated, never a human review. The
# review bots post on most revisions, so leaving them out made their
# comment count as the first reaction.
_BOT_HANDLES = frozenset({
    "phab-bot", "Lando", "lando", "lando-bot", "Herald",
    "reviewbot", "reviewhelper-bot", "media-bot", "hackbot",
})

# Bump when `parse_timeline` output changes, so raw_data entries written
# by an older parser are re-parsed from the HTML cache.
# 2: every title of a transaction group is parsed (landing, "planned
#    changes", and create / add-reviewer titles that weren't first).
# 3: review-bot comments no longer count as the first reaction in the
#    stored time_to_react / time_to_accept.
# 4: multi-reviewer titles ("added reviewers: a, b", "edited reviewers,
#    added: …; removed: …") give one add/remove-reviewer event each.
PARSER_VERSION = 4

# Revision states after which the page no longer changes in ways the
# stats read. Any other state means a cached page can be stale.
TERMINAL_STATUSES = frozenset({"Closed", "Abandoned"})

# Action verbs we recognise (Phab's wording, lowercased). Order matters
# only for `_REVIEW_ACTIONS`; the verb→action map is exhaustive over what
# we see in dom/media revisions and falls back to "other" for anything new.
_VERB_TO_ACTION: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^created this revision\b"),                "create"),
    (re.compile(r"^accepted this revision\b"),               "accept"),
    (re.compile(r"^requested changes to this revision\b"),   "request-changes"),
    (re.compile(r"^rejected this revision\b"),               "reject"),
    (re.compile(r"^abandoned this revision\b"),              "abandon"),
    (re.compile(r"^reclaimed this revision\b"),              "reclaim"),
    (re.compile(r"^reopened this revision\b"),               "reopen"),
    (re.compile(r"^requested review of this revision\b"),    "request-review"),
    (re.compile(r"^published this revision\b"),              "publish"),
    (re.compile(r"^closed this revision\b"),                 "close"),
    (re.compile(r"^planned changes to this revision\b"),     "plan-changes"),
    # Landing: an actor-less title "Closed by commit r… (authored by X)".
    (re.compile(r"^Closed by commit\b"),                     "close"),
    (re.compile(r"^updated this revision\b"),                "update-diff"),
    (re.compile(r"^added (?:a comment|inline comments?)\b"), "comment"),
    (re.compile(r"^added a reviewer\b"),                     "add-reviewer"),
    (re.compile(r"^removed a reviewer\b"),                   "remove-reviewer"),
    (re.compile(r"^added a child revision\b"),               "add-child"),
    (re.compile(r"^added a parent revision\b"),              "add-parent"),
    (re.compile(r"^marked \d+ inline\b"),                    "mark-done"),
    (re.compile(r"^changed the visibility\b"),               "change-visibility"),
    (re.compile(r"^retitled this revision\b"),               "retitle"),
    (re.compile(r"^edited the summary\b"),                   "edit-summary"),
    (re.compile(r"^changed the edit policy\b"),              "change-policy"),
]

_REVIEW_ACTIONS = frozenset({"accept", "request-changes", "reject", "comment"})

# Each real timeline event is wrapped in a transaction-anchor container.
# Splitting on that boundary cleanly separates events from page metadata
# (sidebar reviewers, header byline) that would otherwise match our
# actor/verb/timestamp pattern. The class string can carry extra modifiers
# like `phui-timeline-green` (used for accept events), so we match any
# `phui-timeline-shell` class prefix.
_TRANSACTION_SPLIT_RE = re.compile(
    r'<div class="phui-timeline-shell[^"]*" data-sigil="transaction anchor-container"'
)

# One transaction group can hold several titles (e.g. "planned changes"
# then "created this revision", or "This revision was landed…" then
# "Closed by commit…" then "X added a commit"). They share the group's
# single print-only timestamp, so each title is parsed as its own event.
_TITLE_RE = re.compile(
    r'<div class="phui-timeline-title[^"]*">(.*?)</div>', re.DOTALL
)
# Bots use bare `phui-handle`; users use `phui-handle phui-link-person`.
_HANDLE_RE = re.compile(r'class="phui-handle[^"]*"[^>]*>([^<]+)</a>')
_PRINT_ONLY_RE = re.compile(r'<span class="print-only"[^>]*>([^<]+)</span>')

_TS_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\s*\(UTC([+-]\d+)\)"
)

# The revision state tag ("Needs Review", "Closed", …) in the page header.
_STATUS_RE = re.compile(
    r'<div class="phui-header-subheader"><span class="phui-tag-view[^"]*">'
    r'<span class="phui-tag-core[^"]*">(?:<span[^>]*></span>)?([^<]+)</span>'
)
# Restricted (security) revisions serve Phab's Login page, with a 200,
# to anonymous fetches.
_LOGIN_TITLE_RE = re.compile(r"<title>\s*Login\b")

# Page header always has: `Authored by <strong><a href="/p/<handle>/">...`.
# Reliable even when the timeline pages out the `created this revision`
# event for older revisions.
_AUTHOR_HEADER_RE = re.compile(
    r'Authored by\s*<strong>\s*<a\s+href="/p/([^/]+)/"'
)


@dataclass(frozen=True)
class Event:
    timestamp: datetime
    actor: str
    action: str
    raw_verb: str
    # For add-reviewer / remove-reviewer events: the target reviewer
    # handle (individual or group like "media-playback-reviewers").
    target: str | None = None


_RETRY_STATUSES = ("429", "500", "502", "503", "504")
_MAX_RETRIES = 4


class FetchError(RuntimeError):
    pass


def fetch_revision_page(
    d_number: int | str,
    *,
    timeout: float = 20.0,
    max_retries: int = _MAX_RETRIES,
) -> str:
    """One-shot fetch via a temporary Playwright browser.

    Cheap for spot checks (a few pages) but spins up a fresh Chromium
    per call. For bulk runs, use `PlaywrightFetcher` to reuse the
    browser across many fetches.
    """
    with PlaywrightFetcher() as f:
        return f.fetch(d_number, timeout=timeout, max_retries=max_retries)


async def bulk_fetch_async(
    d_numbers: list[str],
    *,
    concurrency: int = 5,
    timeout: float = 30.0,
    on_each: Callable | None = None,
) -> dict[str, str | Exception]:
    """Fetch many revision pages concurrently using Playwright async.

    Returns `{d_number: html_str | Exception}`. Each fetch uses its own
    `page` inside one shared `browser` instance — keeps memory low
    (~150 MB total) while running up to `concurrency` requests in
    flight at once.

    `on_each(d, result)` is called as each fetch completes; useful for
    progress reporting and incremental persistence.
    """
    import asyncio
    from playwright.async_api import async_playwright

    sem = asyncio.Semaphore(concurrency)
    results: dict[str, str | Exception] = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)

        async def fetch_one(d: str) -> None:
            async with sem:
                page = await browser.new_page(user_agent=_UA)
                try:
                    d_int = int(d.lstrip("D"))
                    url = f"{_HOST}/D{d_int}"
                    resp = await page.goto(url, timeout=int(timeout * 1000))
                    if resp and resp.status == 200:
                        html = await page.content()
                        results[d] = html
                    else:
                        results[d] = FetchError(
                            f"{url}: HTTP {resp.status if resp else '?'}"
                        )
                except Exception as e:
                    results[d] = e
                finally:
                    await page.close()
                    if on_each is not None:
                        on_each(d, results[d])

        await asyncio.gather(*(fetch_one(d) for d in d_numbers))
        await browser.close()
    return results


class PlaywrightFetcher:
    """Reusable Playwright session for bulk fetches.

    Mozilla Phabricator's Varnish CDN blocks urllib and curl after a
    few hundred requests from one IP, but accepts a real Chromium
    handshake the same way it accepts a browser visit. Driving
    Chromium via Playwright dodges the block; the only cost is ~3-5 s
    per page (browser-internal navigation + render).

    Use as a context manager:

        with PlaywrightFetcher() as f:
            for d in d_numbers:
                html = f.fetch(d)
    """

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._page = None

    def __enter__(self) -> "PlaywrightFetcher":
        # Local import so the rest of the module (parser, tests) stays
        # importable without playwright installed.
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._page = self._browser.new_page(user_agent=_UA)
        return self

    def __exit__(self, *exc) -> None:
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

    def _load(
        self, go: Callable, url: str, *, max_retries: int,
        result: Callable | None = None,
    ) -> str:
        """Run `go()` (returns a Response) until a 200, backing off on
        429 / 5xx. Returns `result(resp)`, by default the page HTML."""
        import time
        backoff = 30.0
        last_err = ""
        for attempt in range(max_retries):
            resp = go()
            status = resp.status if resp else 0
            if status == 200:
                return result(resp) if result else self._page.content()
            last_err = f"HTTP {status}"
            if str(status) in _RETRY_STATUSES and attempt < max_retries - 1:
                time.sleep(backoff)
                backoff = min(backoff * 2, 300.0)
                continue
            break
        raise FetchError(f"{url}: {last_err}")

    def fetch_url(
        self, url: str, *, timeout: float = 20.0,
        max_retries: int = _MAX_RETRIES,
    ) -> str:
        ms = int(timeout * 1000)
        return self._load(
            lambda: self._page.goto(url, timeout=ms), url,
            max_retries=max_retries,
        )

    def submit_form(
        self, url: str, *, timeout: float = 60.0,
        max_retries: int = _MAX_RETRIES,
    ) -> str:
        """Load a pre-filled form and click its submit button. Returns
        the HTML of the page the submit navigates to."""
        ms = int(timeout * 1000)

        def go():
            resp = self._page.goto(url, timeout=ms)
            if not resp or resp.status != 200:
                return resp
            with self._page.expect_navigation(timeout=ms) as nav:
                self._page.click("button[type=submit]")
            return nav.value

        return self._load(go, url, max_retries=max_retries)

    def submit_form_redirect(
        self, url: str, *, timeout: float = 60.0, max_retries: int = 1,
    ) -> str:
        """Submit a pre-filled form and return the URL it redirects to,
        without waiting for that page to render."""
        ms = int(timeout * 1000)

        def go():
            resp = self._page.goto(url, timeout=ms)
            if not resp or resp.status != 200:
                return resp
            with self._page.expect_navigation(
                    timeout=ms, wait_until="commit") as nav:
                self._page.click("button[type=submit]")
            return nav.value

        return self._load(go, url, max_retries=max_retries,
                          result=lambda resp: resp.url)

    def fetch(
        self,
        d_number: int | str,
        *,
        timeout: float = 20.0,
        max_retries: int = _MAX_RETRIES,
    ) -> str:
        d_int = int(str(d_number).lstrip("D"))
        return self.fetch_url(
            f"{_HOST}/D{d_int}", timeout=timeout, max_retries=max_retries,
        )


def _parse_timestamp(s: str) -> datetime | None:
    m = _TS_RE.search(s)
    if not m:
        return None
    y, mo, d, hh, mm, ss, off = m.groups()
    return datetime(
        int(y), int(mo), int(d), int(hh), int(mm), int(ss),
        tzinfo=timezone.utc,  # Phab's print-only always renders UTC+0
    )


def _verb_to_action(body_text: str) -> tuple[str, str]:
    verb = body_text.strip()
    for pat, action in _VERB_TO_ACTION:
        if pat.match(verb):
            return action, verb[:120]
    return "other", verb[:120]


# Inside an add-reviewer / remove-reviewer body, the target reviewer
# appears as a `phui-handle` link immediately after the verb.
_REVIEWER_TARGET_RE = re.compile(
    r"(?:added|removed) a reviewer:\s*([A-Za-z0-9_.\-]+)"
)


# Several reviewers in one transaction: "added reviewers: a, b, c" and
# "edited reviewers, added: a; removed: b, c" (both seen on D208060).
_PLURAL_REVIEWERS_RE = re.compile(r"^(added|removed) reviewers:(.*)$")
_EDITED_REVIEWERS_RE = re.compile(r"^edited reviewers,(.*)$")
_EDITED_PART_RE = re.compile(r"\b(added|removed):([^;]*)")
_HANDLE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-]+")


def _handle_list(text: str) -> list[str]:
    """Handles in a comma-separated list ending in "." (tag-stripped).

    Tag stripping leaves the sentence end as " ." — whatever follows it
    (the "Jun 10 2024, 3:34 PM" timestamp) is not part of the list.
    """
    out = []
    for piece in re.split(r"\s\.(?:\s|$)", text, maxsplit=1)[0].split(","):
        m = _HANDLE_TOKEN_RE.match(piece.strip())
        handle = m.group(0).rstrip(".") if m else ""
        if handle:
            out.append(handle)
    return out


def _reviewer_changes(verb_text: str) -> list[tuple[str, str]]:
    """`(action, target)` per reviewer for the multi-reviewer forms, or
    [] for any other title."""
    verb = {"added": "add-reviewer", "removed": "remove-reviewer"}
    m = _PLURAL_REVIEWERS_RE.match(verb_text)
    if m:
        return [(verb[m.group(1)], h) for h in _handle_list(m.group(2))]
    m = _EDITED_REVIEWERS_RE.match(verb_text)
    if m:
        return [
            (verb[part.group(1)], h)
            for part in _EDITED_PART_RE.finditer(m.group(1))
            for h in _handle_list(part.group(2))
        ]
    return []


def _extract_target(action: str, body_text: str) -> str | None:
    if action not in ("add-reviewer", "remove-reviewer"):
        return None
    m = _REVIEWER_TARGET_RE.search(body_text)
    return m.group(1) if m else None


def extract_author_handle(html: str) -> str | None:
    """The Phab handle of the revision author, from the page header.

    Works for every revision including ones where the `created` event
    has paged off the bottom of the rendered timeline.
    """
    m = _AUTHOR_HEADER_RE.search(html)
    return m.group(1) if m else None


def _strip_tags(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _parse_title(title_html: str) -> tuple[str, str]:
    """`(actor, verb_text)` of one title. Actor is "" when the title
    doesn't start with a handle (e.g. "Closed by commit …")."""
    text = _strip_tags(title_html)
    m = _HANDLE_RE.search(title_html)
    actor = m.group(1).strip() if m else ""
    if actor and text.startswith(actor):
        return actor, text[len(actor):].lstrip(". ").strip()
    return "", text


def extract_status(html: str) -> str | None:
    """The revision state shown in the page header, e.g. "Needs Review"."""
    m = _STATUS_RE.search(html)
    return m.group(1).strip() if m else None


def is_login_page(html: str) -> bool:
    return bool(_LOGIN_TITLE_RE.search(html))


def events_from_raw(raw: dict) -> list[Event]:
    """Rebuild `Event`s from a persisted raw_data entry."""
    return [
        Event(
            timestamp=datetime.fromisoformat(e["ts"]),
            actor=e.get("actor") or "",
            action=e["action"],
            raw_verb="",  # not persisted
            target=e.get("target"),
        )
        for e in raw.get("events", [])
    ]


def parse_timeline(html: str) -> list[Event]:
    events: list[Event] = []
    chunks = _TRANSACTION_SPLIT_RE.split(html)
    # First chunk is the page preamble before any transaction — skip.
    for chunk in chunks[1:]:
        ts_match = _PRINT_ONLY_RE.search(chunk)
        ts = _parse_timestamp(ts_match.group(1)) if ts_match else None
        if ts is None:
            continue
        for title_html in _TITLE_RE.findall(chunk):
            actor, verb_text = _parse_title(title_html)
            if not verb_text:
                continue
            changes = _reviewer_changes(verb_text)
            if changes:
                events.extend(
                    Event(timestamp=ts, actor=actor, action=action,
                          raw_verb=verb_text[:120], target=target)
                    for action, target in changes
                )
                continue
            action, raw_verb = _verb_to_action(verb_text)
            events.append(
                Event(
                    timestamp=ts,
                    actor=actor,
                    action=action,
                    raw_verb=raw_verb,
                    target=_extract_target(action, verb_text),
                )
            )
    return events


def first_member_review_action(
    events: Iterable[Event],
    *,
    members: frozenset[str],
    author: str | None,
) -> Event | None:
    for e in events:
        if e.action not in _REVIEW_ACTIONS:
            continue
        if e.actor == author:
            continue
        if e.actor in _BOT_HANDLES:
            continue
        if e.actor not in members:
            continue
        return e
    return None


def first_review_action(
    events: Iterable[Event],
    *,
    author: str | None,
    action: str | None = None,
) -> Event | None:
    """Like `first_member_review_action` but unconstrained on actor —
    returns the earliest non-author, non-bot review (or accept, if
    `action` is `"accept"`). Used to measure how long ANY of an
    author's patches wait for a reaction, regardless of which group
    or individual ended up being the reviewer.
    """
    for e in events:
        if action is None:
            if e.action not in _REVIEW_ACTIONS:
                continue
        elif e.action != action:
            continue
        if e.actor == author or e.actor in _BOT_HANDLES:
            continue
        return e
    return None
