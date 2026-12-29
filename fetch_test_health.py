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
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reviewstats.commit_files import fetch_commit_files_cached
from reviewstats.github_commits import _get_auth_token
from reviewstats.github_http import NETWORK_ERRORS
from reviewstats.testhealth import (
    TASK_KINDS,
    task_defs,
    test_def_lines,
    TASK_WPT_DIRS,
    gecko_task_entries,
    summarize_tasks,
    tasks_point,
    wpt_task_entries,
    coverage_depth,
    fix_commits,
    fuzz_targets,
    regression_found_by,
    summarize_regressions,
    COVERAGE_PLATFORMS,
    configs_from_tasks,
    manifest_meta,
    parse_variants_yml,
    media_wpt_dirs,
    attach_skip_reasons,
    known_identifiers,
    parse_reftest_lists,
    reftest_includes,
    summarize_reftests,
    unknown_identifiers,
    landed_a_disable,
    gecko_point,
    rule_line,
    upsert_point,
    coverage_suites,
    wpt_conditions,
    STOCKWELL_WINDOW_DAYS,
    in_playback_scope,
    interop_by_dir,
    drop_foreign_dir_disables,
    wpt_fyi_counts,
    skip_annotations,
    stale_skips,
    summarize_intermittents,
    summarize_manifest_tests,
    summarize_coverage,
    summarize_wpt_metadata,
)

UA = "firefox-review-stats (media dashboard; github.com/alastor0325/firefox-review-stats)"
TC_INDEX = "https://firefox-ci-tc.services.mozilla.com/api/index/v1/task"
TC_QUEUE = "https://firefox-ci-tc.services.mozilla.com/api/queue/v1/task"
TEST_INFO_NS = "gecko.v2.mozilla-central.latest.source.test-info-all"
WPT_SUMMARY_NS = "gecko.v2.mozilla-central.latest.source.source-wpt-metadata-summary"
TEST_INFO = f"{TC_INDEX}/{TEST_INFO_NS}/artifacts/public/test-info-all-tests.json"
WPT_SUMMARY = f"{TC_INDEX}/{WPT_SUMMARY_NS}/artifacts/public/summary.json"
DECISION_NS = "gecko.v2.mozilla-central.latest.taskgraph.decision"
TARGET_TASKS = f"{TC_INDEX}/{DECISION_NS}/artifacts/public/target-tasks.json"
RAW_MANIFEST = "https://raw.githubusercontent.com/mozilla-firefox/firefox/{rev}/{path}"
WPT_ROOT = "testing/web-platform/tests/"
COMMIT_FILES_CACHE = Path(".commit_files_cache")
# Searchfox lags mozilla-central; a link to a newer revision does not load.
SEARCHFOX_HEAD = "https://searchfox.org/firefox-main/commit-info/HEAD"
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
                              "last_change_time,cf_last_resolved,summary,whiteboard"})
        out.update({str(b["id"]): b for b in got["bugs"]})
    return out


def _mark_disabling_landings(bugs: dict[str, dict]) -> None:
    """Set `landed_disable` on FIXED bugs whose landing comment disables a test."""
    fixed = sorted(i for i, b in bugs.items() if b.get("resolution") == "FIXED")
    for i in range(0, len(fixed), 50):
        batch = fixed[i:i + 50]
        got = _json(f"{BUGZILLA}/{batch[0]}/comment", {"ids": batch[1:],
                                                       "include_fields": "text"})
        for bug_id, v in got["bugs"].items():
            bugs[bug_id]["landed_disable"] = landed_a_disable(
                [c["text"] for c in v["comments"]])


def _task(namespace: str) -> dict:
    """The Taskcluster task behind an index namespace."""
    task_id = _json(f"{TC_INDEX}/{namespace}")["taskId"]
    return _json(f"{TC_QUEUE}/{task_id}")


def _manifest_text(path: str, src: Path | None, rev: str) -> str | None:
    if src:
        f = src / path
        return f.read_text(encoding="utf-8") if f.exists() else None
    try:
        return _get(RAW_MANIFEST.format(rev=rev, path=path), timeout=60).decode()
    except NETWORK_ERRORS:
        return None


def fetch_manifest_texts(tests, src, rev) -> dict[str, str]:
    """In-scope manifests and reftest lists, at the artifact's revision.

    Fetched at the revision the conditions came from, so line links and
    conditions agree. Included reftest lists are followed.
    """
    todo = sorted({m for t in tests for m in t.get("manifest") or []
                   if in_playback_scope(m) and m.endswith((".toml", ".list"))
                   and not m.endswith(("perftest.toml", "Cargo.toml"))})
    texts: dict[str, str] = {}
    while todo:
        m = todo.pop()
        if m in texts:
            continue
        text = _manifest_text(m, src, rev)
        if text is None:
            print(f"WARNING manifest not fetched: {m}", file=sys.stderr)
            continue
        texts[m] = text
        if m.endswith(".list"):
            todo += reftest_includes(text, m)
    return texts


def fetch_staleness(texts, wpt, now):
    anns = []
    for m, text in sorted(texts.items()):
        anns += skip_annotations(text, m)
    for d in wpt.values():
        for r in d["listed"]:
            off = [p for p, st in r["states"].items() if st == "disabled"]
            if off:
                anns.append({"file": f"testing/web-platform/meta/{r['test']}.ini",
                             "line": None, "section": r["test"], "key": "wpt-disabled",
                             "cond": ", ".join(off), "bugs": r["bugs"]})
    bugs = _bugs({b for a in anns for b in a["bugs"]})
    _mark_disabling_landings(bugs)
    stale = stale_skips(anns, bugs, now)
    stale["manifests"] = len(texts)
    return stale, anns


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


def fetch_interop(dirs):
    runs = _json(WPT_FYI, {"label": ["master", "experimental"],
                           "product": ["firefox", "chrome", "safari", "edge"],
                           "aligned": "true", "max-count": 1})
    results = {}
    for r in runs:
        summary = _json(r["results_url"], timeout=300)
        results[r["browser_name"]] = {k: wpt_fyi_counts(v) for k, v in summary.items()
                                      if isinstance(v, dict) and "c" in v}
    view = interop_by_dir(results, list(dirs))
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


def fetch_coverage_depth(rev):
    """Per-suite coverage at the same upload, decoded one suite at a time."""
    names = [i["name"].rsplit("/", 1)[-1] for i in _gcs_names(
        prefix=f"mozilla-central/{rev}/all:", fields="items(name),nextPageToken")]

    def trees():
        for n in names:
            raw = _get(f"{COVERAGE_RAW}mozilla-central/{rev}/{n}", timeout=600)
            tree = json.loads(subprocess.run(["zstd", "-dqc"], input=raw,
                                             capture_output=True, check=True).stdout)
            yield n[len("all:"):-len(".json.zstd")], tree
    return coverage_depth(trees())


REGRESSION_WINDOW_DAYS = 365


def fetch_regressions(now):
    since = (now - timedelta(days=REGRESSION_WINDOW_DAYS)).date().isoformat()
    bugs = _json(BUGZILLA, {
        "product": "Core", "component": list(MEDIA_COMPONENTS),
        "f1": "regressed_by", "o1": "isnotempty",
        "f2": "creation_ts", "o2": "greaterthan", "v2": since,
        "include_fields": "id,summary,component,keywords,resolution,whiteboard,cf_crash_signature,creator",
        "limit": 0})["bugs"]
    escaped = [b for b in bugs if b["resolution"] == "FIXED"
               and regression_found_by(b) not in ("ci", "build")]
    token = _get_auth_token()
    files: dict[str, list[str] | None] = {}
    ids = [str(b["id"]) for b in escaped]
    for i in range(0, len(ids), 20):
        batch = ids[i:i + 20]
        got = _json(f"{BUGZILLA}/{batch[0]}/comment",
                    {"ids": batch[1:], "include_fields": "text,creator"})["bugs"]
        for bid in batch:
            shas = fix_commits((got.get(bid) or {}).get("comments") or [])
            changed = [f for h in shas for f in fetch_commit_files_cached(
                "mozilla-firefox/firefox", h, cache_dir=COMMIT_FILES_CACHE, token=token)]
            files[bid] = changed if shas else None
    out = summarize_regressions(bugs, files)
    out["window"] = [since, now.date().isoformat()]
    return out


FUZZ_FILES = ("dom/media/fuzz/FuzzMedia.cpp",
              "dom/media/webrtc/tests/fuzztests/sdp_parser_libfuzz.cpp",
              "dom/media/webrtc/transport/fuzztest/stun_parser_libfuzz.cpp",
              "media/libdav1d/test/fuzztest/dav1d_fuzz_adapter.cpp",
              "media/libaom/test/fuzztest/av1_fuzzer.cpp")


def fetch_fuzz(rev):
    texts = {}
    for path in FUZZ_FILES:
        try:
            texts[path] = _get(RAW_MANIFEST.format(rev=rev, path=path), timeout=60).decode()
        except Exception:  # noqa: BLE001 - a moved file is reported as missing
            texts[path] = None
    return {"targets": fuzz_targets(texts), "missing": [p for p, t in texts.items() if t is None]}


def gecko_snapshot(tests, rev, labels, src=None):
    """(manifest texts, manifest summary, reftest summary) at one revision."""
    variants = parse_variants_yml(_get(RAW_MANIFEST.format(
        rev=rev, path="taskcluster/test_configs/variants.yml"), timeout=60).decode())
    configs = configs_from_tasks(labels, variants)
    texts = fetch_manifest_texts(tests, src, rev)
    metas = {k: manifest_meta(v) for k, v in texts.items() if k.endswith(".toml")}
    manifest = summarize_manifest_tests(tests, configs, metas)
    reftests = _section("reftests", lambda: summarize_reftests(
        parse_reftest_lists({k: v for k, v in texts.items() if k.endswith(".list")}),
        configs))
    return texts, manifest, reftests, configs


HISTORY = Path("playback/data_testhealth_history.json")
TASKS_HISTORY = Path("playback/data_tasks_history.json")


def media_tasks(tests, texts, configs, wpt_summary):
    """The normal-job view of the 4 media-only tasks.

    WPT metadata has no dated copy, so `wpt_summary` is None for old
    revisions and only the mochitest tasks are counted then.
    """
    metas = {k: manifest_meta(v) for k, v in texts.items() if k.endswith(".toml")}
    entries = gecko_task_entries(tests, metas)
    if wpt_summary is not None:
        files = {d: sorted({t["test"][len(WPT_ROOT):] for t in tests
                            if t["test"].startswith(f"{WPT_ROOT}{d}/")}) for d in TASK_WPT_DIRS}
        entries += wpt_task_entries(wpt_summary, files)
    return summarize_tasks(entries, configs)


def upstream_dir_ini(summary, dirs, rev):
    """{dir: text of testing/web-platform/meta/<dir>/__dir__.ini} for every
    summary directory under or above `dirs` that has a `disabled` entry."""
    def related(k):
        return any(k == d or k.startswith(d + "/") or d.startswith(k + "/") for d in dirs)
    out = {}
    for k in sorted(k for k, v in summary.items() if v.get("disabled") and related(k)):
        url = RAW_MANIFEST.format(rev=rev, path=f"testing/web-platform/meta/{k}/__dir__.ini")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}),
                                        timeout=60) as r:
                out[k] = r.read().decode()
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            out[k] = ""
    return out


def fetch_test_defs(tasks, tests, texts, link_rev):
    """Where each test in the per-platform lists is defined, at `link_rev`."""
    wanted = set()
    for gv in tasks["groups"].values():
        for x in gv["tasks"].values():
            wanted.update(x.get("not_here_list", []), x.get("disabled_list", []),
                          (d["test"] for d in x.get("by_design_list", [])))
    metas = {k: manifest_meta(v) for k, v in texts.items() if k.endswith(".toml")}
    entries = [e for e in gecko_task_entries(tests, metas) if e["test"] in wanted]
    mtexts = {m: _get(RAW_MANIFEST.format(rev=link_rev, path=m), timeout=60).decode()
              for m in sorted({e["manifest"] for e in entries})}
    defs = test_def_lines(entries, wanted, mtexts)
    for t in wanted - defs.keys():
        defs[t] = {"path": WPT_ROOT + t, "line": None}
    return defs


def update_tasks_history(date, rev, tasks, path=TASKS_HISTORY):
    history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    history = upsert_point(history, tasks_point(date, rev, tasks))
    path.write_text(json.dumps(history, indent=1) + "\n", encoding="utf-8")


def update_history(date, rev, manifest, reftests, path=HISTORY):
    history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    history = upsert_point(history, gecko_point(date, rev, manifest, reftests))
    path.write_text(json.dumps(history, indent=1) + "\n", encoding="utf-8")
    return history


def _section(name, fn, *args):
    try:
        return fn(*args)
    except (*NETWORK_ERRORS, ValueError, KeyError, OSError,
            subprocess.CalledProcessError) as e:
        print(f"WARNING {name} skipped: {e}", file=sys.stderr)
        return None


def _is_safe_to_write(new_total: int, path: Path) -> bool:
    """Refuse a fetch that lost over half the tests the last one had."""
    if not path.exists():
        return new_total > 0
    old = (json.loads(path.read_text(encoding="utf-8")).get("manifest") or {}).get("total") or 0
    return new_total >= old / 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--team", default="playback")
    ap.add_argument("--src", type=Path,
                    help="Local Firefox checkout to read manifests from, "
                         "instead of GitHub at the artifact's revision.")
    ap.add_argument("--refresh", action="store_true",
                    help="Re-download the Taskcluster artifacts even if cached.")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    warnings: list[str] = []

    info_task = _task(TEST_INFO_NS)
    rev = info_task["payload"]["env"]["GECKO_HEAD_REV"]
    # Cached per revision: an older cache must not pair with a newer `rev`.
    info = _cached_json(TEST_INFO, f"test-info-all-tests-{rev[:12]}.json", a.refresh)
    tests = [t for group in info["tests"].values() for t in group]

    # What CI schedules, from the latest m-c decision task, read with the
    # variant definitions at the artifact's revision.
    decision = _task(DECISION_NS)
    decision_rev = decision["payload"]["env"].get("GECKO_HEAD_REV", "")
    variants = parse_variants_yml(_get(RAW_MANIFEST.format(
        rev=rev, path="taskcluster/test_configs/variants.yml"), timeout=60).decode())
    labels = _json(TARGET_TASKS, timeout=300)
    configs = configs_from_tasks(labels, variants)
    print(f"{len(configs)} CI configurations from the task graph", file=sys.stderr)

    texts, manifest, reftests_snapshot, _ = gecko_snapshot(tests, rev, labels, a.src)
    print(f"manifest tests in scope: {manifest['total']} at {rev[:12]}", file=sys.stderr)
    for c in manifest["unparsed"]:
        warnings.append(f"unparsed condition counted as unknown: {c!r}")
    for v in manifest["unknown_os_versions"]:
        warnings.append(f"a condition names os_version {v!r}, which no modeled CI config runs")
    known = known_identifiers(configs)
    conds = [c for t in tests if in_playback_scope(t.get("test", ""))
             for k in ("skip-if", "run-if") for c in (t.get(k) or "").splitlines() if c.strip()]
    for name in sorted(unknown_identifiers(conds, known)):
        warnings.append(f"condition identifier {name!r} is not modeled; it reads as false")

    reftests = reftests_snapshot
    if reftests:
        expected = sum(1 for t in tests if in_playback_scope(t.get("test", ""))
                       and (t.get("manifest") or [""])[0].endswith(".list"))
        if reftests["total"] != expected:
            warnings.append(f"reftest lists parsed to {reftests['total']} tests; "
                            f"test-info lists {expected}")

    # Links on the page use the revision Searchfox has indexed, and line
    # numbers read at that revision.
    link_rev = (_section("searchfox head", lambda: _json(SEARCHFOX_HEAD)[0]["rev"]) or rev)
    kind_texts = {p: _get(RAW_MANIFEST.format(rev=link_rev, path=p), timeout=60).decode()
                  for p in sorted(set(TASK_KINDS.values()))}
    defs = task_defs(kind_texts)
    kind_rule = {"path": "taskcluster/kinds/mochitest/kind.yml",
                 "line": rule_line(kind_texts["taskcluster/kinds/mochitest/kind.yml"],
                                   "mochitest-media", "(?!.*-qr)"),
                 "rule": "(?!.*-qr).*: []"}
    wpt_dirs = media_wpt_dirs(_get(RAW_MANIFEST.format(
        rev=rev, path="testing/web-platform/moz.build"), timeout=60).decode())
    wpt_files = {d: sorted({t["test"][len(WPT_ROOT):] for t in tests
                            if t["test"].startswith(f"{WPT_ROOT}{d}/")}) for d in wpt_dirs}
    wpt_task = _section("wpt task", _task, WPT_SUMMARY_NS)
    wpt_summary = _section("wpt summary", _cached_json, WPT_SUMMARY,
                           f"wpt-summary-{re.sub(r'[^0-9]', '', (wpt_task or {}).get('created', ''))}.json",
                           a.refresh)
    if wpt_summary:
        dir_ini = upstream_dir_ini(wpt_summary, list(wpt_dirs), rev)
        wpt_summary = drop_foreign_dir_disables(wpt_summary, dir_ini)
        print("WPT dirs with a _mozilla-only disable: "
              f"{sorted(k for k, t in dir_ini.items() if not re.search(r'(?m)^disabled\s*:', t))}", file=sys.stderr)
    wpt = _section("wpt metadata", lambda: summarize_wpt_metadata(
        wpt_summary, wpt_files, configs)) if wpt_summary else None
    if wpt_summary:
        for name in sorted(unknown_identifiers(wpt_conditions(wpt_summary, wpt_dirs), known)):
            warnings.append(f"WPT metadata identifier {name!r} is not modeled; it reads as false")

    tasks = _section("media tasks", media_tasks, tests, texts, configs, wpt_summary)
    test_defs = _section("test definitions", fetch_test_defs, tasks, tests, texts,
                         link_rev) if tasks else None
    stale_and_anns = _section("staleness", fetch_staleness, texts, wpt or {}, now)
    stale, anns = stale_and_anns if stale_and_anns else (None, [])
    attach_skip_reasons(manifest["listed"], anns)

    intermittents = _section("intermittents", fetch_intermittents, now)
    interop = _section("interop", fetch_interop, wpt_dirs)
    coverage = _section("coverage", fetch_coverage)
    if coverage:
        coverage["suites"] = coverage_suites(labels, variants)
    depth = _section("coverage depth", fetch_coverage_depth, coverage["rev"]) if coverage else None
    regressions = _section("regressions", fetch_regressions, now)
    fuzz = _section("fuzz targets", fetch_fuzz, rev)

    as_of = re.search(r"as of (\d{4}-\d{2}-\d{2})", info.get("description", ""))
    sources = {
        "test_info": {"url": TEST_INFO, "date": as_of.group(1) if as_of else info_task["created"]},
        "task_graph": {"url": TARGET_TASKS, "date": decision["created"]},
        "wpt_summary": {"url": WPT_SUMMARY, "date": wpt_task["created"] if wpt_task else None},
        "intermittents": {"date": intermittents["window"][1] if intermittents else None},
        "interop": {"date": min(r["date"] for r in interop["runs"].values()) if interop else None},
        "coverage": {"date": coverage["uploaded"] if coverage else None},
    }
    data = {
        "fetched_at": now.isoformat(timespec="seconds"),
        "revision": rev,
        "decision_revision": decision_rev,
        "wpt_dirs": wpt_dirs,
        "kind_rule": kind_rule,
        "task_defs": defs,
        "test_defs": test_defs or {},
        "searchfox_rev": link_rev,
        "configs": configs,
        "sources": sources,
        "warnings": warnings,
        "manifest": manifest,
        "reftests": reftests,
        "wpt": wpt,
        "stale": stale,
        "intermittents": intermittents,
        "interop": interop,
        "coverage": coverage,
        "coverage_depth": depth,
        "regressions": regressions,
        "fuzz": fuzz,
        "tasks": tasks,
    }
    for w in warnings:
        print(f"WARNING {w}", file=sys.stderr)
    path = Path(a.team) / "data_testhealth.json"
    if not _is_safe_to_write(manifest["total"], path):
        print(f"refusing to write {path}: test count fell to {manifest['total']}",
              file=sys.stderr)
        return 1
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"wrote {path}", file=sys.stderr)
    date = sources["test_info"]["date"][:10]
    update_history(date, rev, manifest, reftests, Path(a.team) / HISTORY.name)
    print(f"trend point {date} written", file=sys.stderr)
    # The trend counts the mochitest tasks only: old weeks have no WPT metadata.
    trend = _section("media tasks trend", media_tasks, tests, texts, configs, None)
    if trend:
        update_tasks_history(date, rev, trend, Path(a.team) / TASKS_HISTORY.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
