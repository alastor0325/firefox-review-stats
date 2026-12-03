"""Keep analyzer tests offline.

`_analyze_for_team` runs the review-request search for any team with a
`group_phid`. Tests that don't exercise it get an empty search result
instead of a real Playwright session against Phab.
"""

import pytest

import analyze_phab


@pytest.fixture(autouse=True)
def _offline_request_search(monkeypatch):
    monkeypatch.setattr(analyze_phab, "fetch_search_results",
                        lambda urls, link_urls=(): ([], [None] * len(link_urls)))
