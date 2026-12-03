"""Tests for the review-request trend charts in Team View / Per-week."""

import json
import re

from reviewstats.render import render_html
from tests.unit.render.test_weekly_trend_sort import _MINIMAL_DATA

_TREND = {
    "weeks": ["2026-W47", "2026-W48"], "overdue_days": 7,
    "n_requests": 3, "n_skipped": 1, "n_fetch_failures": 0,
    "pending": [{"week": "2026-W47", "not_overdue": 1, "overdue": 0,
                 "team": 0, "mozilla": 0, "external": 1},
                {"week": "2026-W48", "not_overdue": 0, "overdue": 1,
                 "team": 0, "mozilla": 1, "external": 0}],
    "new_requests": [{"week": "2026-W47", "total": 2, "team": 1,
                      "mozilla": 0, "external": 1,
                      "external_authors": ["canalun"]},
                     {"week": "2026-W48", "total": 1, "team": 0,
                      "mozilla": 1, "external": 0,
                      "external_authors": []}],
}


def _sections(html: str) -> list[str]:
    return re.findall(r'<section class="request-trend"[^>]*>.*?</section>',
                      html, re.DOTALL)


def _block(html: str) -> str:
    return html.split('<div id="request-trend-block"', 1)[1].split(
        "<!-- ============= TEAM WAIT-TIME (most recent week only)", 1)[0]


def test_sections_live_in_the_period_views_not_per_week():
    html = render_html(_MINIMAL_DATA)
    opening = html.split('<div id="request-trend-block"', 1)[1].split(">", 1)[0]
    # total-only = shown for 6m / 3m / 1m, hidden in Per-Week.
    assert 'class="team-only total-only"' in opening
    assert 'style="display:none"' in opening
    secs = _sections(_block(html))
    assert len(secs) == 2
    assert 'id="chart-request-pending"' in secs[0]
    assert 'id="chart-request-new"' in secs[1]
    weekly = html.split('<div class="team-only weekly-only">', 1)[1].split(
        "<!-- ============= MEMBER DROPDOWN", 1)[0]
    assert "chart-request" not in weekly


def test_rendered_with_the_team_period_view():
    html = render_html(_MINIMAL_DATA)
    body = html.split("function renderTeamTotalView(periodKey)", 1)[1].split(
        "\n}\n", 1)[0]
    assert "renderRequestTrend(periodKey);" in body
    fn = html.split("function renderRequestTrend(periodKey)", 1)[1].split(
        "\n}\n", 1)[0]
    assert "if (!rt || !rt.weeks.length) return;" in fn


def test_each_period_shows_only_its_trailing_weeks():
    html = render_html(_MINIMAL_DATA)
    fn = html.split("function sliceRequestTrend(rt, periodKey)", 1)[1].split(
        "\n}\n", 1)[0]
    assert "rt.period_weeks[periodKey]" in fn
    assert "arr.slice(-n)" in fn


def test_payload_is_embedded():
    phab = {"n": 0, "request_trend": _TREND}
    html = render_html(_MINIMAL_DATA, phab_data=phab)
    m = re.search(r"const PHAB_DATA = (.*?);\n", html)
    assert json.loads(m.group(1))["request_trend"] == _TREND


def test_series_and_origin_split_are_wired():
    html = render_html(_MINIMAL_DATA)
    js = html.split("function renderRequestTrend(periodKey)", 1)[1].split(
        "\n}\n", 1)[0]
    for key in ("r.not_overdue", "r.overdue", "r.team", "r.mozilla",
                "r.external", "'team'", "'mozilla'", "'external'"):
        assert key in js
    assert "stacked: true" in js
    # Pending chart: total always shown, breakdown follows the toggle.
    assert "'Total pending'" in js
    assert "ds.group === 'total' || ds.group === requestPendingSplit" in js
    assert "request-trend-coverage" in js


def test_pending_split_toggle_defaults_to_age():
    html = render_html(_MINIMAL_DATA)
    toggle = html.split('id="request-pending-split"', 1)[1].split("</div>", 1)[0]
    assert 'data-split="age" aria-pressed="true"' in toggle
    assert 'data-split="origin" aria-pressed="false"' in toggle


def test_split_toggle_does_not_share_the_libwebrtc_filter_class():
    # The libwebrtc table queries every `.lw-filter` on the page.
    html = render_html(_MINIMAL_DATA)
    toggle = re.search(r'id="request-pending-split".*?</div>', html, re.DOTALL)
    assert toggle and "split-pill" in toggle.group(0)
    assert "lw-filter\"" not in toggle.group(0)


def test_each_chart_has_a_hidden_phab_list_link():
    html = render_html(_MINIMAL_DATA)
    for sid in ("request-pending-phab", "request-new-phab"):
        m = re.search(rf'<div class="phab-list-link" id="{sid}" hidden><a target="_blank" rel="noopener">', html)
        assert m, sid
