#!/usr/bin/env python3
"""Fetch test-health inputs for the Tests subview of Media Health.

Writes `<team>/data_testhealth.json`. Thin I/O only; every count is computed
by `reviewstats.testhealth`.

    python fetch_test_health.py                  # playback, GitHub manifests
    python fetch_test_health.py --src ~/firefox  # read manifests locally

Sources, all public and anonymous:

  * Taskcluster `source.test-info-all` → `test-info-all-tests.json` (~23 MB,
    daily): every test with its raw skip-if / run-if conditions.
  * Taskcluster `source.source-wpt-metadata-summary` → `summary.json`
    (~43 MB): Gecko WPT expectations, including `disabled` and `intermittent`
    with OS conditions.
  * The manifests themselves (GitHub raw or a local checkout): the artifact
    strips the `# Bug NNN` comments that the staleness check needs.
  * Bugzilla REST: cited bugs, and open intermittent bugs in media components.
  * Treeherder `failures` / `failuresbybug`: classified failures, 21 days.
  * wpt.fyi aligned experimental runs: cross-browser pass rates.
  * The relman code-coverage GCS bucket (what Searchfox shows since
    coverage.moz.tools was retired in March 2026): line coverage for
    linux / windows / android. Needs the `zstd` CLI.

Each source is independent. One failing leaves its section out of the page;
only the test-info artifact is required, since the score rests on it.
"""

import argparse
import gzip
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reviewstats.github_http import NETWORK_ERRORS
from reviewstats.testhealth import (
    COVERAGE_PLATFORMS,
    STOCKWELL_WINDOW_DAYS,
    WPT_DIRS,
    in_playback_scope,
    interop_by_dir,
    skip_annotations,
    stale_skips,
    summarize_intermittents,
    summarize_manifest_tests,
    summarize_coverage,
    summarize_wpt_metadata,
)

UA = "firefox-review-stats (media dashboard; github.com/alastor0325/firefox-review-stats)"
TC_INDEX = "https://firefox-ci-tc.services.mozilla.com/api/index/v1/task"
TEST_INFO = (f"{TC_INDEX}/gecko.v2.mozilla-central.latest.source.test-info-all"
             "/artifacts/public/test-info-all-tests.json")
WPT_SUMMARY = (f"{TC_INDEX}/gecko.v2.mozilla-central.latest.source."
               "source-wpt-metadata-summary/artifacts/public/summary.json")
RAW_MANIFEST = "https://raw.githubusercontent.com/mozilla-firefox/firefox/main/{}"
BUGZILLA = "https://bugzilla.mozilla.org/rest/bug"
TREEHERDER = "https://treeherder.mozilla.org/api"
WPT_FYI = "https://wpt.fyi/api/runs"
COVERAGE_BUCKET = "https://storage.googleapis.com/storage/v1/b/relman-code-coverage-prod/o"
COVERAGE_RAW = "https://storage.googleapis.com/relman-code-coverage-prod/"

MEDIA_COMPONENTS = (
    "Audio/Video", "Audio/Video: Playback", "Audio/Video: cubeb",
    "Audio/Video: GMP", "Audio/Video: Web Codecs",
    "Audio/Video: MediaStreamGraph", "Audio/Video: Recording", "Web Audio",
)
# failuresbybug costs one call per bug; the top bugs carry most failures.
PLATFORM_SAMPLE_BUGS = 25

CACHE = Path("artifacts/testhealth")


def _get(url: str, params: dict | None = None, timeout: float = 120) -> bytes:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except NETWORK_ERRORS:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def _json(url: str, params: dict | None = None, timeout: float = 120):
    raw = _get(url, params, timeout)
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass
    return json.loads(raw)


def _cached_json(url: str, name: str, refresh: bool):
    path = CACHE / name
    if refresh or not path.exists() or time.time() - path.stat().st_mtime > 20 * 3600:
        CACHE.mkdir(parents=True, exist_ok=True)
        print(f"  downloading {name}", file=sys.stderr)
        path.write_bytes(_get(url, timeout=600))
    return json.loads(path.read_text(encoding="utf-8"))


def _bugs(ids: set[str]) -> dict[str, dict]:
    out, ids_sorted = {}, sorted(ids)
    for i in range(0, len(ids_sorted), 100):
        got = _json(BUGZILLA, {
            "id": ",".join(ids_sorted[i:i + 100]),
            "include_fields": "id,status,resolution,creation_time,"
                              "last_change_time,summary"})
        out.update({str(b["id"]): b for b in got["bugs"]})
    return out


def _manifest_text(path: str, src: Path | None) -> str | None:
    if src:
        f = src / path
        return f.read_text(encoding="utf-8") if f.exists() else None
    try:
        return _get(RAW_MANIFEST.format(path), timeout=60).decode()
    except NETWORK_ERRORS:
        return None


def fetch_staleness(tests, wpt, src, now):
    manifests = sorted({m for t in tests for m in t.get("manifest") or []
                        if in_playback_scope(m) and m.endswith((".toml", ".list"))
                        and not m.endswith(("perftest.toml", "Cargo.toml"))})
    anns = []
    for m in manifests:
        text = _manifest_text(m, src)
        if text is not None:
            anns += skip_annotations(text, m)
    for d in wpt.values():
        for r in d["disabled"]:
            anns.append({"file": f"testing/web-platform/meta/{r['test']}.ini",
                         "line": None, "section": r["test"], "key": "wpt-disabled",
                         "cond": ", ".join(r["platforms"]), "bugs": r["bugs"]})
    bugs = _bugs({b for a in anns for b in a["bugs"]})
    stale = stale_skips(anns, bugs, now)
    stale["manifests"] = len(manifests)
    return stale


def fetch_intermittents(now):
    end = now.date()
    start = end - timedelta(days=STOCKWELL_WINDOW_DAYS)
    bugs = _json(BUGZILLA, {
        "product": "Core", "component": list(MEDIA_COMPONENTS),
        "keywords": "intermittent-failure", "resolution": "---",
        "include_fields": "id,summary,component,creation_time,whiteboard",
        "limit": 0})["bugs"]
    ids = {b["id"] for b in bugs}
    counts = {r["bug_id"]: r["bug_count"]
              for r in _json(f"{TREEHERDER}/failures/",
                             {"startday": start, "endday": end, "tree": "trunk"})
              if r.get("bug_id") in ids}
    top = sorted(counts, key=lambda b: -counts[b])[:PLATFORM_SAMPLE_BUGS]
    rows = {}
    for bug in top:
        rows[bug] = _json(f"{TREEHERDER}/failuresbybug/",
                          {"startday": start, "endday": end, "tree": "trunk", "bug": bug})
        time.sleep(0.5)
    s = summarize_intermittents(bugs, counts, rows, now)
    s["window"] = [start.isoformat(), end.isoformat()]
    return s


def fetch_interop():
    runs = _json(WPT_FYI, {"label": ["master", "experimental"],
                           "product": ["firefox", "chrome", "safari"],
                           "aligned": "true", "max-count": 1})
    results = {}
    for r in runs:
        summary = _json(r["results_url"], timeout=300)
        results[r["browser_name"]] = {k: v["c"] for k, v in summary.items()
                                      if isinstance(v, dict) and "c" in v}
    view = interop_by_dir(results, WPT_DIRS)
    return {"dirs": view,
            "runs": {r["browser_name"]: {"version": r["browser_version"],
                                         "os": r["os_name"],
                                         "date": r["time_start"][:10]} for r in runs}}


def _gcs_names(**query) -> list[dict]:
    out, token = [], None
    while True:
        q = dict(query, maxResults="1000", **({"pageToken": token} if token else {}))
        page = _json(COVERAGE_BUCKET, q)
        out += page.get("items", [])
        token = page.get("nextPageToken")
        if not token:
            return out


def _latest_coverage_rev() -> tuple[str, str]:
    """Newest upload that has every platform; some uploads are partial."""
    items = sorted(_gcs_names(prefix="mozilla-central/",
                              matchGlob="mozilla-central/*/all:all.json.zstd",
                              fields="items(name,updated),nextPageToken"),
                   key=lambda i: i["updated"])
    need = {f"{plat}:all.json.zstd" for plat in COVERAGE_PLATFORMS.values()}
    for it in reversed(items[-40:]):
        rev = it["name"].split("/")[1]
        names = {i["name"].rsplit("/", 1)[-1] for i in _gcs_names(
            prefix=f"mozilla-central/{rev}/", fields="items(name),nextPageToken")}
        if need <= names:
            return rev, it["updated"]
    raise ValueError("no complete coverage upload among the newest 40")


def fetch_coverage():
    rev, uploaded = _latest_coverage_rev()
    trees = {}
    for key, plat in COVERAGE_PLATFORMS.items():
        raw = _get(f"{COVERAGE_RAW}mozilla-central/{rev}/{plat}:all.json.zstd", timeout=600)
        trees[key] = json.loads(subprocess.run(
            ["zstd", "-dqc"], input=raw, capture_output=True, check=True).stdout)
    s = summarize_coverage(trees)
    s["rev"], s["uploaded"] = rev, uploaded
    return s


def _section(name, fn, *args):
    try:
        return fn(*args)
    except (*NETWORK_ERRORS, ValueError, KeyError, OSError,
            subprocess.CalledProcessError) as e:
        print(f"WARNING {name} skipped: {e}", file=sys.stderr)
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--team", default="playback")
    ap.add_argument("--src", type=Path,
                    help="Local Firefox checkout to read manifests from, "
                         "instead of GitHub raw.")
    ap.add_argument("--refresh", action="store_true",
                    help="Re-download the Taskcluster artifacts even if cached.")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)

    info = _cached_json(TEST_INFO, "test-info-all-tests.json", a.refresh)
    tests = [t for group in info["tests"].values() for t in group]
    manifest = summarize_manifest_tests(tests)
    print(f"manifest tests in scope: {manifest['total']}", file=sys.stderr)
    for c in manifest["unparsed"]:
        print(f"WARNING unparsed condition: {c!r}", file=sys.stderr)

    wpt_totals = {}
    for d in WPT_DIRS:
        prefix = f"testing/web-platform/tests/{d}/"
        wpt_totals[d] = len({t["test"] for t in tests if t["test"].startswith(prefix)})
    wpt = _section("wpt metadata", lambda: summarize_wpt_metadata(
        _cached_json(WPT_SUMMARY, "wpt-summary.json", a.refresh), wpt_totals))

    data = {
        "fetched_at": now.isoformat(timespec="seconds"),
        "sources": {"test_info": TEST_INFO, "wpt_summary": WPT_SUMMARY},
        "manifest": manifest,
        "wpt": wpt,
        "stale": _section("staleness", fetch_staleness, tests, wpt or {}, a.src, now),
        "intermittents": _section("intermittents", fetch_intermittents, now),
        "interop": _section("interop", fetch_interop),
        "coverage": _section("coverage", fetch_coverage),
    }
    path = Path(a.team) / "data_testhealth.json"
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
