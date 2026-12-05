"""Unit tests for the Tests subview of Media Health (reviewstats.testhealth).

The view answers "how much of our test suite actually runs on each platform, and
which skips have outlived their reason". Everything here is pure: the fetcher
hands in already-downloaded artifacts.
"""

from datetime import datetime, timezone

import pytest

from reviewstats.testhealth import (
    PLATFORMS,
    build_testhealth_view,
    coverage_area,
    summarize_coverage,
    eval_condition,
    in_playback_scope,
    interop_by_dir,
    manifest_status,
    platform_envs,
    platform_family,
    skip_annotations,
    stale_skips,
    summarize_intermittents,
    summarize_manifest_tests,
    summarize_wpt_metadata,
)

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


class TestEvalCondition:
    @pytest.mark.parametrize("expr,env,want", [
        ("os == 'android'", {"os": "android"}, True),
        ("os == 'android'", {"os": "linux"}, False),
        ("(os == 'android')", {"os": "android"}, True),
        ("os != 'android'", {"os": "linux"}, True),
        ("!webrtc", {"webrtc": True}, False),
        ("!webrtc", {}, True),
        ("os == 'win' && debug", {"os": "win", "debug": True}, True),
        ("os == 'win' && debug", {"os": "win", "debug": False}, False),
        ("(os == 'android') || tsan", {"os": "linux", "tsan": True}, True),
        ("!(os == 'mac')", {"os": "mac"}, False),
        ("true", {}, True),
        ("verify-standalone", {}, False),
        ("verify-standalone", {"verify-standalone": True}, True),
        ('(os == "win") and not debug', {"os": "win", "debug": False}, True),
        ('(os == "win") and not debug', {"os": "win", "debug": True}, False),
        ("os == 'mac'  &&  processor == 'aarch64'",
         {"os": "mac", "processor": "aarch64"}, True),
    ])
    def test_grammar(self, expr, env, want):
        assert eval_condition(expr, env) is want

    def test_unknown_identifier_is_false_not_an_error(self):
        assert eval_condition("swgl", {"os": "win"}) is False

    def test_and_binds_tighter_than_or(self):
        assert eval_condition("true || false && false", {}) is True

    def test_malformed_raises(self):
        with pytest.raises(ValueError):
            eval_condition("os == ", {})
        with pytest.raises(ValueError):
            eval_condition("os == 'a' )", {})

    def test_never_evaluates_python(self):
        with pytest.raises(ValueError):
            eval_condition("__import__('os')", {})


class TestScope:
    def test_playback_scope(self):
        assert in_playback_scope("dom/media/test/test_a.html")
        assert in_playback_scope("dom/media/webaudio/test/test_b.html")
        assert not in_playback_scope("dom/media/webrtc/tests/x.html")
        assert not in_playback_scope("dom/media/systemservices/x.html")
        assert not in_playback_scope("dom/base/test/x.html")


class TestManifestStatus:
    def test_disabled_only_when_every_config_skips(self):
        envs = platform_envs()["linux"]
        t = {"skip-if": "os == 'linux'"}
        assert manifest_status(t, envs) == "disabled"

    def test_partial_when_some_configs_skip(self):
        envs = platform_envs()["linux"]
        assert manifest_status({"skip-if": "os == 'linux' && debug"}, envs) == "partial"

    def test_run_if_that_never_matches_disables(self):
        envs = platform_envs()["linux"]
        assert manifest_status({"run-if": "os == 'android'"}, envs) == "disabled"

    def test_multiline_conditions_are_or_ed(self):
        envs = platform_envs()["win"]
        t = {"skip-if": "os == 'android'\nos == 'win'"}
        assert manifest_status(t, envs) == "disabled"

    def test_running(self):
        assert manifest_status({}, platform_envs()["mac"]) == "running"

    def test_variant_only_skips_do_not_disable(self):
        # wmfme / mda_gpu are extra variants; the default variant still runs.
        assert manifest_status({"skip-if": "wmfme"}, platform_envs()["win"]) == "running"


def _artifact_entry(test, manifest="dom/media/test/mochitest.toml", **conds):
    return {"test": test, "manifest": [manifest], **conds}


class TestSummarizeManifestTests:
    def test_counts_per_platform_and_lists_disabled(self):
        tests = [
            _artifact_entry("dom/media/test/test_a.html", **{"skip-if": "os == 'android'"}),
            _artifact_entry("dom/media/test/test_b.html"),
            _artifact_entry("dom/media/test/test_c.html", **{"skip-if": "true"}),
            _artifact_entry("dom/media/webrtc/t.html"),
            _artifact_entry("dom/media/test/perf.js",
                            manifest="dom/media/test/perftest.toml"),
            _artifact_entry("dom/media/test/reftest.html",
                            manifest="dom/media/test/reftest.list"),
        ]
        s = summarize_manifest_tests(tests)
        assert s["total"] == 3
        assert s["by_platform"]["linux"]["disabled"] == 1
        assert s["by_platform"]["android"]["disabled"] == 2
        assert s["by_platform"]["android"]["running"] == 1
        dis = {d["test"]: d["platforms"] for d in s["disabled"]}
        assert dis["dom/media/test/test_c.html"] == list(PLATFORMS)
        assert dis["dom/media/test/test_a.html"] == ["android"]

    def test_counts_suites_from_manifest_name(self):
        tests = [
            _artifact_entry("dom/media/test/browser/b.js",
                            manifest="dom/media/test/browser/browser.toml"),
            _artifact_entry("dom/media/test/a.html"),
        ]
        s = summarize_manifest_tests(tests)
        assert s["by_suite"] == {"browser": 1, "mochitest": 1}
        assert s["by_platform"]["android"]["total"] == 1
        assert s["by_platform"]["android"]["not_scheduled"] == 1
        assert s["by_platform"]["linux"]["total"] == 2

    def test_disabled_counts_per_suite_and_platform(self):
        s = summarize_manifest_tests([
            _artifact_entry("dom/media/test/browser/b.js",
                            manifest="dom/media/test/browser/browser.toml",
                            **{"skip-if": "os == 'linux'"}),
            _artifact_entry("dom/media/test/a.html"),
        ])
        assert s["suite_disabled"]["browser"] == {
            "linux": 1, "win": 0, "mac": 0, "android": 0}
        assert s["suite_disabled"]["mochitest"]["android"] == 0
        assert s["suite_disabled"]["browser"]["android"] == 0  # not scheduled

    def test_unparseable_condition_is_reported_not_counted(self):
        s = summarize_manifest_tests([
            _artifact_entry("dom/media/test/a.html", **{"skip-if": "os =="}),
        ])
        assert s["unparsed"] == ["os =="]
        assert s["by_platform"]["linux"]["disabled"] == 0


_WPT_SUMMARY = {
    "media-source": {"_tests": {
        "a.html": {"_filename": "a.html", "disabled": [
            [None, "https://bugzilla.mozilla.org/show_bug.cgi?id=1288343"]]},
        "b.html": {"_filename": "b.html", "intermittent": [
            ['(os == "win") and debug\n', ["OK", "CRASH"]]]},
        "c.any.html": {"_filename": "c.any.js", "disabled": [
            ['(os == "android")\n', "bug 2"]]},
        "c.any.worker.html": {"_filename": "c.any.js", "disabled": [
            ['(os == "android")\n', "bug 2"]]},
    }},
    "media-source/sub": {"disabled": [['os == "mac"', "dir off"]],
                         "_tests": {"d.html": {"_filename": "d.html"}}},
    "webcodecs": {"_tests": {"e.html": {"_filename": "e.html"}}},
}


class TestWptMetadata:
    def test_counts_files_not_variants(self):
        s = summarize_wpt_metadata(_WPT_SUMMARY, {"media-source": 10, "webcodecs": 5})
        ms = s["media-source"]
        assert ms["tests"] == 10
        assert ms["by_platform"]["linux"]["disabled"] == 1
        assert ms["by_platform"]["android"]["disabled"] == 2
        assert ms["by_platform"]["win"]["intermittent"] == 1
        assert ms["by_platform"]["linux"]["intermittent"] == 0

    def test_file_disabled_only_when_every_variant_is(self):
        summary = {"webcodecs": {"_tests": {
            "f.any.html?vp8": {"_filename": "f.any.js",
                               "disabled": [['os == "android"', "bug 7"]]},
            "f.any.html?av1": {"_filename": "f.any.js"},
        }}}
        s = summarize_wpt_metadata(summary, {"webcodecs": 1})
        assert s["webcodecs"]["by_platform"]["android"]["disabled"] == 0

    def test_parent_directory_disable_is_inherited(self):
        summary = {"encrypted-media": {"disabled": [['os == "win"', "bug 8"]]},
                   "encrypted-media/sub": {"_tests": {
                       "x.html": {"_filename": "x.html"}}}}
        s = summarize_wpt_metadata(summary, {"encrypted-media": 1})
        assert s["encrypted-media"]["by_platform"]["win"]["disabled"] == 1
        assert s["encrypted-media"]["by_platform"]["mac"]["disabled"] == 0

    def test_directory_level_disabled_covers_its_tests(self):
        s = summarize_wpt_metadata(_WPT_SUMMARY, {"media-source": 10})
        assert s["media-source"]["by_platform"]["mac"]["disabled"] == 2

    def test_disabled_reasons_keep_bug_numbers(self):
        s = summarize_wpt_metadata(_WPT_SUMMARY, {"media-source": 10})
        reasons = s["media-source"]["disabled"]
        assert {"test": "media-source/a.html", "platforms": list(PLATFORMS),
                "bugs": ["1288343"]} in reasons


_MANIFEST = '''[DEFAULT]
skip-if = ["os == 'android'"] # Bug 1111111

["test_a.html"]
skip-if = [
  "os == 'win' && debug", # Bug 2222222
  "os == 'mac'",
]

["test_b.html"]
disabled = "Bug 3333333"
run-if = ["os == 'linux'"]
'''


class TestSkipAnnotations:
    def test_parses_inline_multiline_and_disabled(self):
        anns = skip_annotations(_MANIFEST, "dom/media/test/mochitest.toml")
        got = [(a["section"], a["cond"], a["bugs"]) for a in anns]
        assert got == [
            ("DEFAULT", "os == 'android'", ["1111111"]),
            ("test_a.html", "os == 'win' && debug", ["2222222"]),
            ("test_a.html", "os == 'mac'", []),
            ("test_b.html", "disabled", ["3333333"]),
        ]

    def test_reftest_list_lines(self):
        text = "skip-if(Android) fails-if(winWidget) == a.html a-ref.html # bug 4444444\n"
        anns = skip_annotations(text, "dom/media/test/reftest/reftest.list")
        assert [(a["key"], a["cond"], a["bugs"]) for a in anns] == [
            ("skip-if", "Android", ["4444444"]),
            ("fails-if", "winWidget", ["4444444"]),
        ]


class TestStaleSkips:
    def test_fixed_bug_is_a_reenable_candidate(self):
        anns = [
            {"file": "f.toml", "line": 1, "section": "a", "key": "skip-if",
             "cond": "os == 'win'", "bugs": ["1"]},
            {"file": "f.toml", "line": 2, "section": "b", "key": "skip-if",
             "cond": "os == 'mac'", "bugs": ["2"]},
            {"file": "f.toml", "line": 3, "section": "c", "key": "skip-if",
             "cond": "os == 'mac'", "bugs": []},
        ]
        bugs = {
            "1": {"id": 1, "status": "RESOLVED", "resolution": "FIXED",
                  "creation_time": "2020-12-04T00:00:00Z",
                  "last_change_time": "2021-01-01T00:00:00Z", "summary": "s"},
            "2": {"id": 2, "status": "NEW", "resolution": "",
                  "creation_time": "2025-12-04T00:00:00Z",
                  "last_change_time": "2026-01-01T00:00:00Z", "summary": "t"},
        }
        s = stale_skips(anns, bugs, NOW)
        assert s["total"] == 3
        assert s["cite_bug"] == 2
        assert s["no_bug"] == 1
        assert [c["bug"] for c in s["candidates"]] == [1]
        assert s["candidates"][0]["kind"] == "manifest"
        assert s["candidates_by_kind"] == {"manifest": 1, "wpt": 0}
        assert s["candidates"][0]["closed_days"] > 1000
        assert s["median_bug_age_days"] == (2191 + 365) / 2

    def test_candidates_are_grouped_by_bug(self):
        anns = [{"file": "r.list", "line": n, "section": None, "key": "skip-if",
                 "cond": "Android", "bugs": ["4"]} for n in (1, 2)]
        bugs = {"4": {"id": 4, "status": "RESOLVED", "resolution": "FIXED",
                      "creation_time": "2024-01-01T00:00:00Z",
                      "last_change_time": "2024-02-01T00:00:00Z", "summary": "s"}}
        s = stale_skips(anns, bugs, NOW)
        assert len(s["candidates"]) == 2
        assert len(s["candidate_bugs"]) == 1
        assert [k["line"] for k in s["candidate_bugs"][0]["skips"]] == [1, 2]

    def test_wpt_disabled_entries_are_their_own_kind(self):
        anns = [{"file": "testing/web-platform/meta/x.html.ini", "line": None,
                 "section": "x.html", "key": "wpt-disabled", "cond": "linux",
                 "bugs": ["5"]}]
        bugs = {"5": {"id": 5, "status": "RESOLVED", "resolution": "FIXED",
                      "creation_time": "2024-01-01T00:00:00Z",
                      "last_change_time": "2024-02-01T00:00:00Z", "summary": "s"}}
        assert stale_skips(anns, bugs, NOW)["candidates_by_kind"] == {
            "manifest": 0, "wpt": 1}

    def test_closed_but_not_fixed_counts_separately(self):
        anns = [{"file": "f", "line": 1, "section": "a", "key": "skip-if",
                 "cond": "x", "bugs": ["9"]}]
        bugs = {"9": {"id": 9, "status": "RESOLVED", "resolution": "INCOMPLETE",
                      "creation_time": "2024-01-01T00:00:00Z",
                      "last_change_time": "2024-02-01T00:00:00Z", "summary": "s"}}
        s = stale_skips(anns, bugs, NOW)
        assert s["candidates"] == []
        assert s["cite_closed"] == 1


class TestIntermittents:
    def test_platform_family(self):
        assert platform_family("windows11-64-24h2") == "windows"
        assert platform_family("linux2404-64-asan") == "linux"
        assert platform_family("macosx1500-aarch64") == "mac"
        assert platform_family("android-em-14-x86_64") == "android"
        assert platform_family("something") == "other"

    def test_summary(self):
        bugs = [
            {"id": 1, "summary": "a", "component": "Audio/Video: Playback",
             "creation_time": "2020-01-01T00:00:00Z", "whiteboard": "[stockwell disabled]"},
            {"id": 2, "summary": "b", "component": "Web Audio",
             "creation_time": "2026-11-01T00:00:00Z", "whiteboard": ""},
            {"id": 3, "summary": "c", "component": "Audio/Video",
             "creation_time": "2019-01-01T00:00:00Z", "whiteboard": ""},
        ]
        counts = {1: 10, 2: 4}
        rows = {1: [{"platform": "windows11-64"}] * 7 + [{"platform": "linux2404-64"}] * 3,
                2: [{"platform": "android-em-14"}] * 4}
        s = summarize_intermittents(bugs, counts, rows, NOW)
        assert s["open"] == 3
        assert s["firing"] == 2
        assert s["failures"] == 14
        assert s["old_open"] == 2
        assert [b["id"] for b in s["old_firing"]] == [1]
        assert s["by_platform"] == {"windows": 7, "linux": 3, "android": 4, "mac": 0}
        assert s["stockwell"] == {"disabled": 1}
        assert s["over_stockwell"] == []

    def test_over_stockwell_threshold(self):
        bugs = [{"id": 1, "summary": "a", "component": "c",
                 "creation_time": "2026-01-01T00:00:00Z", "whiteboard": ""}]
        s = summarize_intermittents(bugs, {1: 150}, {}, NOW)
        assert [b["id"] for b in s["over_stockwell"]] == [1]


class TestInterop:
    def test_rates_and_firefox_only(self):
        res = {
            "firefox": {"/media-source/a.html": [1, 2], "/media-source/b.html": [2, 2],
                        "/webcodecs/c.html": [0, 1]},
            "chrome": {"/media-source/a.html": [2, 2], "/media-source/b.html": [2, 2],
                       "/webcodecs/c.html": [1, 1]},
            "safari": {"/media-source/a.html": [2, 2], "/media-source/b.html": [1, 2]},
        }
        s = interop_by_dir(res, ["media-source", "webcodecs"])
        ms = s["media-source"]
        assert ms["firefox"] == 75.0
        assert ms["chrome"] == 100.0
        assert ms["safari"] == 75.0
        assert ms["firefox_only"] == 1
        assert ms["tests"] == 2
        assert s["webcodecs"]["firefox_only"] == 0  # absent in safari
        assert s["webcodecs"]["firefox"] is None
        assert s["webcodecs"]["tests"] == 0

    def test_rates_ignore_tests_missing_from_one_run(self):
        res = {"firefox": {"/d/a.html": [1, 1], "/d/x.html": [0, 9]},
               "chrome": {"/d/a.html": [1, 1]}, "safari": {"/d/a.html": [1, 1]}}
        assert interop_by_dir(res, ["d"])["d"]["firefox"] == 100.0


class TestBuildView:
    def _raw(self):
        return {
            "fetched_at": "2026-12-04T00:00:00Z",
            "manifest": {"total": 100, "by_suite": {}, "unparsed": [], "disabled": [],
                         "by_platform": {p: {"disabled": d, "partial": 0, "running": 100 - d,
                                             "total": 100, "not_scheduled": 0}
                                         for p, d in zip(PLATFORMS, (5, 5, 5, 20))}},
            "wpt": {"media-source": {"tests": 100, "disabled": [], "by_platform": {
                p: {"disabled": d, "intermittent": 1}
                for p, d in zip(PLATFORMS, (0, 0, 0, 30))}}},
        }

    def test_score_is_share_of_tests_that_run(self):
        v = build_testhealth_view(self._raw())
        sc = {s["platform"]: s for s in v["scorecard"]}
        assert sc["linux"]["running_pct"] == 97.5
        assert sc["android"]["running_pct"] == 75.0
        assert sc["android"]["disabled"] == 50
        assert v["best"] == "linux"
        assert v["worst"] == "android"

    def test_missing_sections_are_none(self):
        v = build_testhealth_view(self._raw())
        assert v["intermittents"] is None
        assert v["interop"] is None
        assert v["stale"] is None
        assert v["coverage"] is None

    def test_empty_input(self):
        assert build_testhealth_view(None) is None


def _tree(files):
    root = {"children": {}}
    for path, c, t in files:
        node = root
        parts = path.split("/")
        for part in parts[:-1]:
            node = node["children"].setdefault(part, {"children": {}})
        node["children"][parts[-1]] = {"linesCovered": c, "linesTotal": t}
    return root


class TestCoverage:
    def test_area(self):
        assert coverage_area("dom/media/MediaDecoder.cpp") == "(top-level)"
        assert coverage_area("dom/media/eme/x.cpp") == "eme"
        assert coverage_area("dom/media/platforms/wmf/x.cpp") == "platforms/wmf"

    def test_scope_tests_and_vendored_code_are_excluded(self):
        tree = _tree([
            ("dom/media/A.cpp", 50, 100),
            ("dom/media/eme/B.cpp", 0, 100),
            ("dom/media/gtest/T.cpp", 0, 1000),
            ("dom/media/webrtc/W.cpp", 0, 1000),
            ("dom/media/platforms/ffmpeg/ffmpeg6/F.h", 0, 1000),
        ])
        s = summarize_coverage({"all": tree, "linux": tree})
        assert s["platforms"]["all"] == {"covered": 50, "total": 200, "pct": 25.0}
        assert s["areas"]["eme"] == {"lines": 100, "all": 0.0, "linux": 0.0}
        assert list(s["areas"])[0] == "eme"  # lowest first
        assert [f["path"] for f in s["low_coverage"]] == ["dom/media/eme/B.cpp"]
        assert s["low_coverage_count"] == 1

    def test_scorecard_carries_coverage_and_none_for_mac(self):
        raw = TestBuildView()._raw()
        raw["coverage"] = {"platforms": {"linux": {"pct": 66.9}, "win": {"pct": 70.6}}}
        sc = {x["platform"]: x for x in build_testhealth_view(raw)["scorecard"]}
        assert sc["linux"]["line_coverage"] == 66.9
        assert sc["mac"]["line_coverage"] is None
