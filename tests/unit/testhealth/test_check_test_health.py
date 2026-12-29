import json
from datetime import datetime, timedelta, timezone

from check_test_health import check
from reviewstats.testhealth import GROUPS, MEDIA_TASKS

NOW = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)


def _write(tmp_path, fetched=NOW, prev_applicable=100, page_fetched=None, drop=None):
    fa = fetched.isoformat(timespec="seconds")
    data = {
        "fetched_at": fa, "revision": "a" * 40, "decision_revision": "b" * 40,
        "searchfox_rev": "c" * 40,
        "tasks": {"groups": {g: {"applicable": 100, "tasks": {t: {"state": "ok"} for t in MEDIA_TASKS}}
                             for g in GROUPS},
                  "tests": {t: 10 for t in MEDIA_TASKS}},
        "task_defs": {t: {"path": "k.yml", "line": 1} for t in MEDIA_TASKS},
        "test_defs": {"dom/media/test/a.html": {"path": "m.toml", "line": 3}},
        "interop": {"runs": {b: {} for b in ("firefox", "chrome", "safari", "edge")},
                    "dirs": {"webvtt": {"tests": 3, "subtests": {"firefox": [314, 505]}},
                             "media": {"tests": 0, "subtests": {"firefox": [0, 0]}}}},
    }
    if drop:
        data.pop(drop)
    (tmp_path / "data_testhealth.json").write_text(json.dumps(data))
    prev = (fetched - timedelta(days=7)).date().isoformat()
    hist = [{"date": prev, "groups": {g: {"applicable": prev_applicable} for g in GROUPS}},
            {"date": fetched.date().isoformat(), "groups": {g: {"applicable": 100} for g in GROUPS}}]
    (tmp_path / "data_tasks_history.json").write_text(json.dumps(hist))
    ids = "".join(f'<div id="{e}"></div>' for e in ("th-score", "th-trend", "th-grid", "th-jobs", "th-interop"))
    (tmp_path / "index.html").write_text(
        f'{ids}<script>const TESTHEALTH = {{"fetched_at": "{page_fetched or fa}"}};</script>')
    return tmp_path


def test_current_data_and_page_pass(tmp_path):
    assert check(_write(tmp_path), NOW, 3) == []


def test_stale_data_fails(tmp_path):
    out = check(_write(tmp_path, fetched=NOW - timedelta(days=8)), NOW, 3)
    assert any("days old" in p for p in out)


def test_page_rendered_from_other_data_fails(tmp_path):
    out = check(_write(tmp_path, page_fetched="2026-12-21T18:00:00+00:00"), NOW, 3)
    assert any(p.startswith("page: embeds data fetched") for p in out)


def test_collapsed_count_fails(tmp_path):
    out = check(_write(tmp_path, prev_applicable=200), NOW, 3)
    assert any("applicable tests moved 200 -> 100" in p for p in out)


def test_missing_links_fail(tmp_path):
    assert "test_defs is empty: the per-test Searchfox links are gone" in check(
        _write(tmp_path, drop="test_defs"), NOW, 3)
