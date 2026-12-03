"""Tests for the review-request trend step of analyze_phab."""

import dataclasses
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import analyze_phab
from reviewstats.teams import PLAYBACK_TEAM, WEBRTC_TEAM

_GROUP = PLAYBACK_TEAM.group


def _raw(d: str, *, answered: bool) -> dict:
    events = [{"ts": "2026-11-02T00:00:00+00:00", "actor": "canalun",
               "action": "create"}]
    if answered:
        events.append({"ts": "2026-11-03T00:00:00+00:00",
                       "actor": "padenot", "action": "accept"})
    return {"d_number": d, "author": "canalun",
            "created_at": "2026-11-02T00:00:00+00:00", "events": events}


def _saved(link_urls):
    return [f"Q{i}" for i in range(len(link_urls))]


def _run(tmp_path: Path, *, team, search,
         cached_html: dict[str, str] | None = None, saved=None):
    raw_dir = tmp_path / "raw_data"
    raw_dir.mkdir()
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    for d, html in (cached_html or {}).items():
        (cache_dir / f"{d}.html").write_text(html)
    (raw_dir / "D1.json").write_text(json.dumps(_raw("D1", answered=True)))
    (raw_dir / "D2.json").write_text(json.dumps(_raw("D2", answered=False)))
    fetched: list[list[str]] = []

    async def fake_bulk(d_numbers, *, concurrency, on_each):
        fetched.append(list(d_numbers))
        return {}

    with patch.object(analyze_phab, "_OUT_DIR", tmp_path), \
         patch.object(analyze_phab, "_RAW_DIR", raw_dir), \
         patch.object(analyze_phab, "_HTML_CACHE_DIR", cache_dir), \
         patch.object(analyze_phab, "fetch_commits", return_value=[]), \
         patch.object(analyze_phab, "fetch_search_results",
                      side_effect=lambda urls, link_urls: (
                          search(urls), (saved or _saved)(link_urls),
                      )) as search_mock, \
         patch.object(analyze_phab, "bulk_fetch_async", fake_bulk):
        analyze_phab._analyze_for_team(
            team, repo="r", since="2026-10-01T00:00:00Z", concurrency=1,
            force=False, failures={},
        )
    data = json.loads((tmp_path / team.slug / "data_phab.json").read_text())
    return data, fetched, search_mock


def test_refetches_only_missing_and_still_waiting(tmp_path):
    data, fetched, _ = _run(
        tmp_path, team=PLAYBACK_TEAM,
        search=lambda urls: ["D1", "D2", "D3"],
    )
    # D1 answered -> final; D2 waiting -> refetch; D3 missing -> fetch.
    assert fetched == [["D3", "D2"]]
    trend = data["request_trend"]
    assert trend["n_requests"] == 2
    assert trend["n_fetch_failures"] == 0
    assert sum(r["external"] for r in trend["new_requests"]) == 2


def test_search_failure_skips_trend_but_writes_output(tmp_path):
    def boom(urls):
        raise RuntimeError("HTTP 429")
    data, fetched, _ = _run(tmp_path, team=PLAYBACK_TEAM, search=boom)
    assert "request_trend" not in data
    assert fetched == []


def test_skipped_for_teams_without_phid(tmp_path):
    team = dataclasses.replace(WEBRTC_TEAM, group_phid=None)
    data, _, search_mock = _run(tmp_path, team=team,
                                search=lambda urls: ["D1"])
    assert "request_trend" not in data
    search_mock.assert_not_called()


def test_request_search_urls_cover_window_and_older_open():
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    window, older = (
        parse_qs(urlparse(u).query)
        for u in analyze_phab.request_search_urls(
            "PHID-PROJ-x", window_start=start, now=now)
    )
    lead_in = start - timedelta(days=analyze_phab._REQUEST_LEAD_IN_DAYS)
    assert window["createdStart"] == [str(int(lead_in.timestamp()))]
    assert "statuses" not in window
    assert older["statuses"] == ["needs-review"]
    # The older search ends where the window search starts.
    assert older["createdEnd"] == window["createdStart"]
    assert int(older["createdStart"][0]) < int(start.timestamp())


def test_cached_page_with_answer_avoids_refetch(tmp_path):
    """D2's raw is still waiting, but its cached page (newer parser)
    already shows the answer, so no network fetch is needed."""
    answered = _raw("D2", answered=True)
    with patch.object(analyze_phab, "parse_html_to_raw",
                      return_value=answered):
        data, fetched, _ = _run(
            tmp_path, team=PLAYBACK_TEAM,
            search=lambda urls: ["D1", "D2"],
            cached_html={"D2": "<html>"},
        )
    assert fetched == []
    assert data["request_trend"]["n_requests"] == 2


def test_failures_are_counted_per_team(tmp_path):
    """Another team's failure must not mark this team partial or show in
    its coverage note, yet still reach the shared _failures.json list."""
    raw_dir = tmp_path / "raw_data"
    raw_dir.mkdir()
    shared = {"D1": "HTTP 429 (from an earlier team)"}
    with patch.object(analyze_phab, "_OUT_DIR", tmp_path), \
         patch.object(analyze_phab, "_RAW_DIR", raw_dir), \
         patch.object(analyze_phab, "_HTML_CACHE_DIR", tmp_path / "cache"), \
         patch.object(analyze_phab, "fetch_commits", return_value=[]), \
         patch.object(analyze_phab, "fetch_search_results",
                      return_value=(["D1", "D2"], [])), \
         patch.object(analyze_phab, "bulk_fetch_async") as bulk:
        async def fake_bulk(d_numbers, *, concurrency, on_each):
            for d in d_numbers:
                on_each(d, RuntimeError("HTTP 429") if d == "D2" else "<html>")
        bulk.side_effect = fake_bulk
        analyze_phab._analyze_for_team(
            PLAYBACK_TEAM, repo="r", since="2026-10-01T00:00:00Z",
            concurrency=1, force=False, failures=shared,
        )
    data = json.loads((tmp_path / "playback" / "data_phab.json").read_text())
    assert data["meta"]["n_failures"] == 1           # D2 only
    assert data["request_trend"]["n_fetch_failures"] == 1
    assert set(shared) == {"D1", "D2"}


def test_trend_carries_phab_links_per_period(tmp_path):
    data, _, _ = _run(tmp_path, team=PLAYBACK_TEAM, search=lambda urls: ["D1"])
    assert data["request_trend"]["phab_links"] == {
        "needs_review": "Q0", "created_6m": "Q1",
        "created_3m": "Q2", "created_1m": "Q3",
    }


def test_links_that_did_not_save_are_left_out(tmp_path):
    data, _, _ = _run(tmp_path, team=PLAYBACK_TEAM, search=lambda urls: ["D1"],
                      saved=lambda urls: ["Q0", None, "Q2", "Q3"])
    assert data["request_trend"]["phab_links"] == {
        "needs_review": "Q0", "created_3m": "Q2", "created_1m": "Q3"}


def test_request_link_urls():
    start = datetime(2026, 6, 3, tzinfo=timezone.utc)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    urls = analyze_phab.request_link_urls(
        "PHID-PROJ-x", window_start=start, now=now)
    assert list(urls) == ["needs_review", "created_6m", "created_3m", "created_1m"]
    q = {k: parse_qs(urlparse(u).query) for k, u in urls.items()}
    assert q["needs_review"]["statuses"] == ["needs-review"]
    assert "createdStart" not in q["needs_review"]
    assert q["created_1m"]["createdStart"] == [
        str(int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp()))]
    assert "statuses" not in q["created_6m"]
    assert all(v["reviewers"] == ["PHID-PROJ-x"] for v in q.values())
