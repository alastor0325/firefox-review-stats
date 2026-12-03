"""Run the review-request charts' Phabricator links in a real browser.

Each period view shows the saved Phab search for its own weeks, set by
page JavaScript. Skipped without Playwright or a browser, like
test_page_runtime.py.
"""

import pathlib

import pytest

from tests.integration.test_page_runtime import CHROME
from tests.unit.render.test_weekly_trend_sort import _MINIMAL_DATA


_Q = "https://phabricator.services.mozilla.com/differential/query/"
_TREND = {
    "weeks": ["2026-W47", "2026-W48"], "overdue_days": 7,
    "period_weeks": {"6m": None, "3m": 13, "1m": 5},
    "n_requests": 1, "n_restricted": 0, "n_skipped": 0,
    "pending": [{"week": w, "not_overdue": 1, "overdue": 0, "team": 0,
                 "mozilla": 0, "external": 1} for w in ("2026-W47", "2026-W48")],
    "new_requests": [{"week": w, "team": 0, "mozilla": 0, "external": 1,
                      "external_authors": ["x"]} for w in ("2026-W47", "2026-W48")],
    "phab_links": {"needs_review": _Q + "NR/", "created_6m": _Q + "C6/",
                   "created_1m": _Q + "C1/"},
}


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    pytest.importorskip("playwright", reason="playwright not installed")
    from playwright.sync_api import sync_playwright

    from reviewstats.render import render_html

    path = tmp_path_factory.mktemp("request-links") / "index.html"
    path.write_text(render_html(
        _MINIMAL_DATA, phab_data={"n": 0, "request_trend": _TREND},
    ), encoding="utf-8")
    with sync_playwright() as pw:
        launch = {"headless": True}
        if pathlib.Path(CHROME).exists():
            launch["executable_path"] = CHROME
        try:
            browser = pw.chromium.launch(**launch)
        except Exception as exc:
            pytest.skip(f"no Chromium available to execute the page: {exc}")
        p = browser.new_page()
        p.errors = []
        p.on("pageerror", lambda e: p.errors.append(str(e)))
        p.goto(path.resolve().as_uri() + "#team", wait_until="load")
        p.wait_for_function("() => !!Chart.getChart('chart-request-pending')")
        yield p
        browser.close()


def _link(page, sid):
    return page.evaluate(
        "(id) => { const el = document.getElementById(id); const a = el.querySelector('a');"
        " return el.hidden ? null : [a.getAttribute('href'), a.textContent]; }", sid)


def _period(page, key):
    # The minimal report has no 1m / 3m windows, so their buttons are
    # hidden; render the charts for the period directly.
    page.evaluate("(k) => renderRequestTrend(k)", key)


def test_six_month_view_links_both_lists(page):
    assert page.errors == []
    assert _link(page, "request-pending-phab")[0] == _Q + "NR/"
    assert _link(page, "request-new-phab") == [
        _Q + "C6/", "Open the requests created since 2026-W47 on Phabricator ↗"]


def test_each_period_uses_its_own_search(page):
    _period(page, "1m")
    assert _link(page, "request-new-phab")[0] == _Q + "C1/"
    # No saved search for 3m: its link is hidden, the live list stays.
    _period(page, "3m")
    assert _link(page, "request-new-phab") is None
    assert _link(page, "request-pending-phab")[0] == _Q + "NR/"
