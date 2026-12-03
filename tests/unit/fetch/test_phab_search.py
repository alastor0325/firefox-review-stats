"""Tests for the Phab revision-search page parser and URL builder."""

from urllib.parse import parse_qs, urlparse

from reviewstats.phab_search import (
    build_search_url,
    merge_d_numbers,
    parse_search_page,
    saved_query_url,
)
from reviewstats.teams import PLAYBACK_TEAM, TEAMS


# Markup trimmed from a real results page (2026-12-02).
def _item(d: str) -> str:
    return (
        '<li class="phui-oi"><div class="phui-oi-name">'
        f'<span class="phui-oi-objname" data-sigil="ungrabbable">{d}</span> '
        f'<a href="/{d}" class="phui-oi-link" title="t">t</a></div>'
        'Reviewers: <a href="/tag/media-playback-reviewers/" '
        'class="phui-handle">media-playback-reviewers</a></li>'
    )


_PAGER = (
    '<div class="phui-pager-view"><a class="button button-grey" '
    'href="/differential/query/65zRC1WJw0e5/?after=330343" role="button">'
    '<div class="phui-button-text">Next</div></a></div>'
)


def test_parse_page_with_next_link():
    html = _item("D348112") + _item("D348095") + _PAGER
    ds, nxt = parse_search_page(html)
    assert ds == ["D348112", "D348095"]
    assert nxt == "/differential/query/65zRC1WJw0e5/?after=330343"


def test_parse_last_page_has_no_next():
    ds, nxt = parse_search_page(_item("D1"))
    assert ds == ["D1"] and nxt is None


def test_parse_unescapes_html_entities_in_next_link():
    html = '<a href="/differential/query/k/?x=1&amp;after=5">Next</a>'
    assert parse_search_page(html)[1] == "/differential/query/k/?x=1&after=5"


def test_parse_ignores_reviewer_and_body_links():
    html = '<a href="/D999">see D999</a>'
    assert parse_search_page(html) == ([], None)


def test_build_url_uses_phid_status_and_created_range():
    url = build_search_url("PHID-PROJ-x", created_start=1700000000,
                           created_end=1710000000, statuses=("needs-review",))
    u = urlparse(url)
    assert u.path == "/differential/query/advanced/"
    q = parse_qs(u.query)
    assert q == {"reviewers": ["PHID-PROJ-x"], "statuses": ["needs-review"],
                 "createdStart": ["1700000000"],
                 "createdEnd": ["1710000000"], "order": ["newest"]}


def test_build_url_omits_optional_filters():
    q = parse_qs(urlparse(
        build_search_url("PHID-PROJ-x", created_start=1)).query)
    assert set(q) == {"reviewers", "createdStart", "order"}


def test_merge_sorts_numerically_and_dedups():
    assert merge_d_numbers(["D100", "D9", "D9", "D1000"]) == [
        "D9", "D100", "D1000"]


def test_every_team_has_a_distinct_group_phid():
    """Every team page shows the request trend."""
    assert PLAYBACK_TEAM.group_phid == "PHID-PROJ-arjysec4yk5uvikldh4p"
    phids = [t.group_phid for t in TEAMS.values()]
    assert all(p and p.startswith("PHID-PROJ-") for p in phids)
    assert len(set(phids)) == len(phids)


def test_build_url_without_created_start_has_no_date_filter():
    q = parse_qs(urlparse(build_search_url(
        "PHID-PROJ-x", statuses=("needs-review",))).query)
    assert set(q) == {"reviewers", "statuses", "order"}


def test_saved_query_url_drops_the_fragment():
    assert saved_query_url(
        "https://phabricator.services.mozilla.com/differential/query/H0kZxtOC5M8d/#R"
    ) == "https://phabricator.services.mozilla.com/differential/query/H0kZxtOC5M8d/"


def test_saved_query_url_keeps_dots_in_the_key():
    url = "https://phabricator.services.mozilla.com/differential/query/uF22jjxZcO../"
    assert saved_query_url(url + "#R") == url


def test_saved_query_url_rejects_pages_that_are_not_a_saved_query():
    # A form error re-renders the advanced form instead of redirecting.
    assert saved_query_url(
        "https://phabricator.services.mozilla.com/differential/query/advanced/") is None
    assert saved_query_url("https://phabricator.services.mozilla.com/auth/start/") is None


def test_saved_query_url_must_be_on_the_phab_host():
    assert saved_query_url("https://evil.example/differential/query/H0kZxtOC5M8d/") is None


class _FakeFetcher:
    """Stands in for PlaywrightFetcher: one results page per search, and
    a redirect per link search unless the URL is in `fail`."""
    def __init__(self, fail=()):
        self.fail = fail
        self.submitted: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def submit_form(self, url):
        return _item("D2") + _item("D1")

    def submit_form_redirect(self, url):
        from reviewstats.phab_html import FetchError
        self.submitted.append(url)
        if url in self.fail:
            raise FetchError(f"{url}: HTTP 429")
        return f"https://phabricator.services.mozilla.com/differential/query/K{url}/#R"


def test_fetch_returns_d_numbers_and_one_link_per_link_url(monkeypatch):
    from reviewstats import phab_search
    fake = _FakeFetcher(fail=("bad",))
    monkeypatch.setattr(phab_search, "PlaywrightFetcher", lambda: fake)
    d_numbers, links = phab_search.fetch_search_results(
        ["s"], link_urls=["a", "bad", "a"])
    assert d_numbers == ["D1", "D2"]
    q = "https://phabricator.services.mozilla.com/differential/query/"
    # A failed link is None; a repeated search is submitted once.
    assert links == [q + "Ka/", None, q + "Ka/"]
    assert fake.submitted == ["a", "bad"]
