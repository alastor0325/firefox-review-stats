"""List the revisions a Phab review group was asked to review.

The landed-commit pipeline only sees revisions that reached the tree,
so it misses the ones that are still waiting for review, which are
the ones that matter most for an overdue count. Phab's revision search
lists those as well. Like `phab_html`, this drives Chromium through
Playwright instead of Conduit, because of the Varnish limits.

The search form only runs a query on submit. A GET with query
parameters only pre-fills the form, so the fetcher loads the
pre-filled form and then clicks Search. The result URL is a saved
query key, paginated with `?after=<id>` links.
"""

import html as html_lib
import re
from urllib.parse import urlencode

from reviewstats.phab_html import HOST, PlaywrightFetcher


_OBJNAME_RE = re.compile(
    r'<span class="phui-oi-objname"[^>]*>(D\d+)</span>'
)
_NEXT_RE = re.compile(
    r'href="(/differential/query/[^"]*[?&](?:amp;)?after=\d+[^"]*)"'
)

# Hard stop for pagination. 100 rows per page, so this allows 5000
# revisions, far above one group's six months (~1100 for playback).
_MAX_PAGES = 50


def build_search_url(
    group_phid: str,
    *,
    created_start: int,
    created_end: int | None = None,
    statuses: tuple[str, ...] = (),
) -> str:
    """URL of the pre-filled advanced search form.

    Times are Unix timestamps. Phab only resolves a project reviewer
    from its PHID, not from its slug: the slug returns "No data".
    """
    params: list[tuple[str, str]] = [("reviewers", group_phid)]
    if statuses:
        params.append(("statuses", ",".join(statuses)))
    params.append(("createdStart", str(created_start)))
    if created_end is not None:
        params.append(("createdEnd", str(created_end)))
    params.append(("order", "newest"))
    return f"{HOST}/differential/query/advanced/?{urlencode(params)}"


def parse_search_page(html: str) -> tuple[list[str], str | None]:
    """Return `(d_numbers, next_path)` for one results page.

    `next_path` is the host-relative URL of the next page, or None on
    the last page.
    """
    nxt = _NEXT_RE.search(html)
    next_path = html_lib.unescape(nxt.group(1)) if nxt else None
    return _OBJNAME_RE.findall(html), next_path


def merge_d_numbers(d_numbers: list[str]) -> list[str]:
    """Unique D-numbers, sorted by revision id."""
    return sorted(set(d_numbers), key=lambda d: int(d[1:]))


def fetch_search_results(urls: list[str]) -> list[str]:
    """Run each search, following its pagination, in one browser.

    Network I/O. Raises `FetchError` when a page doesn't load, so a
    rate-limited run never reads as "no requests".
    """
    out: list[str] = []
    with PlaywrightFetcher() as f:
        for url in urls:
            html = f.submit_form(url)
            for _ in range(_MAX_PAGES):
                d_numbers, next_path = parse_search_page(html)
                out.extend(d_numbers)
                if not next_path:
                    break
                html = f.fetch_url(HOST + next_path, timeout=60.0)
            else:
                print(f"WARNING: stopped after {_MAX_PAGES} result pages; "
                      f"later revisions are missing: {url}")
    return merge_d_numbers(out)
