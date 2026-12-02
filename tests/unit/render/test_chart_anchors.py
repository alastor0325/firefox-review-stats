"""Tests for per-chart deep links (#view[/period]/<chart>)."""

import re

from reviewstats.render import render_html
from tests.unit.render.test_weekly_trend_sort import _MINIMAL_DATA


def _html() -> str:
    return render_html(_MINIMAL_DATA)


def test_every_chart_canvas_sits_in_a_section_with_a_heading():
    """The anchor is attached to the canvas's section heading, so a chart
    outside a headed section would silently get no link."""
    html = _html()
    sections = re.findall(r"<section\b.*?</section>", html, re.DOTALL)
    in_sections = {c for s in sections if "<h2" in s
                   for c in re.findall(r'<canvas id="(chart-[^"]+)"', s)}
    all_canvases = set(re.findall(r'<canvas id="(chart-[^"]+)"', html))
    # The one exception: the "landed without team review" pie lives in a
    # collapsed drill-down opened from a summary tile, not in a section.
    assert all_canvases - in_sections == {"chart-no-team-review"}


def test_links_are_built_for_every_chart_section():
    html = _html()
    assert "document.querySelectorAll('section canvas[id^=\"chart-\"]')" in html
    assert "sec.dataset.chart = canvas.id.slice('chart-'.length)" in html
    # The link carries the view/period on screen when it is used.
    assert "a.href = '#' + currentHash() + '/' + sec.dataset.chart" in html


def test_hash_routing_opens_a_named_chart():
    html = _html()
    body = html.split("function applyHash()", 1)[1].split("\n}\n", 1)[0]
    assert "else if (card) openChart(decodeURIComponent(card))" in body
    # Views without a period axis put the chart in the second segment.
    assert "openChart(decodeURIComponent(sub))" in body
