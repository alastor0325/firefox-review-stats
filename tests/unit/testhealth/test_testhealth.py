"""Unit tests for the Tests subview of Media Health (reviewstats.testhealth).

The view answers "how much of our test suite actually runs on each platform, and
which skips have outlived their reason". Everything here is pure: the fetcher
hands in already-downloaded artifacts.
"""

from datetime import datetime, timezone

import pytest

from reviewstats.testhealth import (
    PLATFORMS,
    attach_skip_reasons,
    build_testhealth_view,
    classify,
    counted_total,
    coverage_area,
    eval_condition,
    in_playback_scope,
    interop_by_dir,
    is_process_bug,
    known_identifiers,
    parse_reftest_lists,
    platform_family,
    reftest_includes,
    platform_state,
    run_configs,
    run_share,
    skip_annotations,
    source_ages,
    stale_skips,
    summarize_coverage,
    summarize_intermittents,
    summarize_manifest_tests,
    summarize_reftests,
    summarize_wpt_metadata,
    unknown_identifiers,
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

    def test_js_regex_test_from_reftest_lists(self):
        assert eval_condition("gtkWidget&&/^24\\.04$/.test(os_version)",
                              {"gtkWidget": True, "os_version": "24.04"}) is True
        assert eval_condition("!/^15\\.30$/.test(os_version)", {"os_version": "10.15"}) is True
        assert eval_condition("/34/.test(AndroidVersion)", {}) is False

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



class TestCIConfigs:
    def test_wayland_runs_on_2204(self):
        envs = [c["env"] for c in run_configs("linux", "mochitest")]
        assert {(e["os_version"], e["display"]) for e in envs} == {
            ("24.04", "x11"), ("22.04", "wayland")}

    def test_windows_32_bit_is_modeled(self):
        assert any(c["env"]["bits"] == 32 for c in run_configs("win", "mochitest"))

    def test_android_runs_no_browser_chrome(self):
        assert run_configs("android", "browser") == []

    def test_android_hardware_runs_mochitest_media(self):
        assert any(c["name"].startswith("android-hw") for c in run_configs("android", "mochitest"))

    def test_variants_are_separate_runs(self):
        variants = {c["variant"] for c in run_configs("win", "mochitest")}
        assert {None, "wmfme", "mda_gpu"} <= variants
        assert "emesigned+vmpSigned" in {c["variant"] for c in run_configs("win", "wpt")}

    def test_reftests_on_windows_run_on_24h2(self):
        assert {c["env"]["os_version"] for c in run_configs("win", "reftest")
                if c["env"]["bits"] == 64} == {"11.26100"}


class TestClassify:
    def test_states(self):
        assert classify([]) == "not_scheduled"
        assert classify([(None, "run"), (None, "skip")]) == "partial"
        assert classify([(None, "run")]) == "running"
        assert classify([(None, "skip"), ("wmfme", "run")]) == "variant_only"
        assert classify([(None, "na"), ("x", "na")]) == "not_applicable"
        assert classify([(None, "na"), (None, "skip")]) == "disabled"

    def test_run_if_variant_test_runs_in_its_variant(self):
        # test_eme_mfcdm_*: run-if = wmfme. The eval found these read as disabled.
        assert platform_state([], ["wmfme"], "win", "mochitest") == "variant_only"
        assert platform_state([], ["wmfme"], "linux", "mochitest") == "not_applicable"

    def test_skip_without_mda_gpu_runs_on_hardware(self):
        assert platform_state(["!mda_gpu"], [], "win", "mochitest") == "variant_only"

    def test_platform_scoped_test_is_not_applicable_elsewhere(self):
        assert platform_state([], ["os == 'android'"], "mac", "mochitest") == "not_applicable"
        assert platform_state([], ["os == 'android'"], "android", "mochitest") == "running"

    def test_skip_on_wayland_2204_is_partial(self):
        cond = "os == 'linux' && os_version == '22.04' && display == 'wayland'"
        assert platform_state([cond], [], "linux", "mochitest") == "partial"

    def test_webrtc_builds(self):
        # 59 dom/media tests carry skip-if = !webrtc; Firefox builds have it.
        assert platform_state(["!webrtc"], [], "linux", "mochitest") == "running"

    def test_disabled(self):
        assert platform_state(["os == 'android'"], [], "android", "mochitest") == "disabled"

    def test_unparseable_is_unknown(self):
        assert platform_state(["os =="], [], "linux", "mochitest") == "unknown"

    def test_reftest_sandbox_names(self):
        assert platform_state(["Android"], [], "android", "reftest") == "disabled"
        assert platform_state(["cocoaWidget"], [], "mac", "crashtest") == "disabled"
        assert platform_state(["winWidget&&!is64Bit"], [], "win", "reftest") == "partial"

    def test_share_excludes_scoped_away_and_unscheduled(self):
        counts = {"running": 8, "partial": 1, "variant_only": 1, "disabled": 2,
                  "not_applicable": 5, "not_scheduled": 3, "unknown": 0}
        assert counted_total(counts) == 12
        assert run_share(counts) == 83.3


def _artifact_entry(test, manifest="dom/media/test/mochitest.toml", **conds):
    return {"test": test, "manifest": [manifest], **conds}


class TestSummarizeManifestTests:
    def test_counts_and_lists(self):
        tests = [
            _artifact_entry("dom/media/test/test_a.html", **{"skip-if": "os == 'android'"}),
            _artifact_entry("dom/media/test/test_b.html"),
            _artifact_entry("dom/media/test/test_c.html", **{"skip-if": "true"}),
            _artifact_entry("dom/media/test/test_w.html", **{"run-if": "wmfme"}),
            _artifact_entry("dom/media/webrtc/t.html"),
            _artifact_entry("dom/media/test/perf.js", manifest="dom/media/test/perftest.toml"),
            _artifact_entry("dom/media/test/b.js", manifest="dom/media/test/browser.toml"),
        ]
        s = summarize_manifest_tests(tests)
        assert s["total"] == 5
        android = s["by_platform"]["android"]
        assert android["disabled"] == 2
        assert android["not_scheduled"] == 1
        assert android["not_applicable"] == 1
        assert s["by_platform"]["win"]["variant_only"] == 1
        assert s["by_kind"]["browser"]["tests"] == 1
        listed = {t["test"]: t["states"] for t in s["listed"]}
        assert listed["dom/media/test/test_c.html"]["linux"] == "disabled"
        assert "dom/media/test/test_b.html" not in listed

    def test_reports_os_versions_no_config_models(self):
        s = summarize_manifest_tests([_artifact_entry(
            "dom/media/test/a.html", **{"skip-if": "os == 'mac' && os_version == '14.70'"})])
        assert s["unknown_os_versions"] == ["14.70"]

    def test_unknown_identifiers(self):
        assert unknown_identifiers(["swgl && os == 'win'", "foo"], known_identifiers()) == {"foo"}


class TestReftests:
    def test_includes(self):
        text = "skip-if(Android) include ../sub/reftest.list\n# include x.list\n"
        assert reftest_includes(text, "dom/media/test/reftest/reftest.list") == [
            "dom/media/test/sub/reftest.list"]

    def test_include_skip_applies_to_child(self):
        texts = {
            "dom/media/test/reftest/reftest.list":
                "skip-if(Android) include color_quads/reftest.list\n"
                "== a.html a-ref.html\n",
            "dom/media/test/reftest/color_quads/reftest.list":
                "skip-if(winWidget) == b.webm b.png # bug 1234567\n",
            "dom/media/test/crashtests/crashtests.list": "load c.html\nskip load d.html\n",
        }
        tests = {t["test"]: t for t in parse_reftest_lists(texts)}
        assert tests["dom/media/test/reftest/color_quads/b.webm"]["skip_if"] == [
            "Android", "winWidget"]
        assert tests["dom/media/test/reftest/a.html"]["kind"] == "reftest"
        assert tests["dom/media/test/reftest/color_quads/b.webm"]["bugs"] == ["1234567"]
        assert tests["dom/media/test/crashtests/d.html"]["skip_if"] == ["true"]
        s = summarize_reftests(list(tests.values()))
        assert s["by_platform"]["android"]["disabled"] == 2
        assert s["by_platform"]["win"]["disabled"] == 2
        assert s["by_kind"]["crashtest"]["tests"] == 2


_WPT_SUMMARY = {
    "media-source": {"_tests": {
        "a.html": {"_filename": "a.html", "disabled": [
            [None, "https://bugzilla.mozilla.org/show_bug.cgi?id=1288343"]]},
        "b.html": {"_filename": "b.html", "intermittent": [
            ['(os == "win") and debug', ["OK", "CRASH"]]]},
    }},
    "encrypted-media": {"disabled": [
        ["verify", "https://bugzilla.mozilla.org/show_bug.cgi?id=2079432"],
        ['(os == "mac") and not vmpSigned', "https://bugzilla.mozilla.org/show_bug.cgi?id=2067309"],
        ['(os == "linux")', "bug 3333333"],
    ], "_tests": {"e.html": {"_filename": "e.html"}}},
    "webcodecs": {"_tests": {
        "f.any.html?vp8": {"_filename": "f.any.js",
                           "disabled": [['os == "android"', "bug 7"]]},
        "f.any.html?av1": {"_filename": "f.any.js"},
    }},
}
_WPT_FILES = {
    "media-source": ["media-source/a.html", "media-source/b.html", "media-source/c.html"],
    "encrypted-media": ["encrypted-media/e.html", "encrypted-media/sub/no-ini.html"],
    "webcodecs": ["webcodecs/f.any.js"],
}


class TestWptMetadata:
    def _s(self):
        return summarize_wpt_metadata(_WPT_SUMMARY, _WPT_FILES)

    def test_counts(self):
        ms = self._s()["media-source"]
        assert ms["tests"] == 3
        assert ms["by_platform"]["linux"]["disabled"] == 1
        assert ms["by_platform"]["linux"]["running"] == 2
        assert ms["intermittent"]["win"] == 1
        assert ms["intermittent"]["linux"] == 0

    def test_dir_disable_reaches_files_without_metadata(self):
        em = self._s()["encrypted-media"]
        assert em["by_platform"]["linux"]["disabled"] == 2

    def test_signed_variant_runs_eme_on_mac(self):
        em = self._s()["encrypted-media"]
        assert em["by_platform"]["mac"]["variant_only"] == 2
        assert em["by_platform"]["mac"]["disabled"] == 0

    def test_bug_is_from_the_matching_entry_only(self):
        listed = {t["test"]: t for t in self._s()["encrypted-media"]["listed"]}
        assert listed["encrypted-media/e.html"]["bugs"] == ["2067309", "3333333"]
        assert "2079432" not in listed["encrypted-media/sub/no-ini.html"]["bugs"]

    def test_file_disabled_only_when_every_variant_is(self):
        wc = self._s()["webcodecs"]
        assert wc["by_platform"]["android"]["disabled"] == 0


class TestStaleSkips:
    def _bug(self, i, status="RESOLVED", resolution="FIXED", summary="s",
             created="2020-12-04T00:00:00Z"):
        return {"id": i, "status": status, "resolution": resolution,
                "creation_time": created,
                "last_change_time": "2021-01-01T00:00:00Z", "summary": summary}

    def _ann(self, line, bugs, key="skip-if"):
        return {"file": "f.toml", "line": line, "section": "t", "key": key,
                "cond": "x", "bugs": bugs}

    def test_fixed_bug_is_a_reenable_candidate(self):
        anns = [self._ann(1, ["1"]), self._ann(2, ["2"]), self._ann(3, [])]
        bugs = {"1": self._bug(1),
                "2": self._bug(2, "NEW", "", created="2025-12-04T00:00:00Z")}
        s = stale_skips(anns, bugs, NOW)
        assert (s["total"], s["cite_bug"], s["no_bug"]) == (3, 2, 1)
        assert [c["bug"] for c in s["candidates"]] == [1]
        assert s["candidates_by_kind"] == {"manifest": 1, "wpt": 0}
        assert s["median_bug_age_days"] == (2191 + 365) / 2

    def test_fail_if_is_not_a_skip(self):
        s = stale_skips([self._ann(1, ["1"], key="fail-if"),
                         self._ann(2, ["1"], key="fails-if")], {"1": self._bug(1)}, NOW)
        assert s["total"] == 0
        assert s["expected_failures"] == 2
        assert s["candidates"] == []

    def test_process_bug_is_demoted(self):
        assert is_process_bug("Disable EME persistent-license WPT")
        assert is_process_bug("Run mochitest-browser-chrome (opt) on macosx1500-aarch64-vms")
        assert is_process_bug("Add macosx1500 platform")
        assert not is_process_bug("Non PCM encoded Wave files do not play")
        s = stale_skips([self._ann(1, ["1"])],
                        {"1": self._bug(1, summary="Disable test_x on Android")}, NOW)
        assert s["candidates_by_kind"] == {"manifest": 0, "wpt": 0}
        assert s["process_bug_skips"] == 1
        assert s["candidate_bugs"][0]["process_bug"] is True

    def test_grouped_by_bug(self):
        s = stale_skips([self._ann(1, ["4"]), self._ann(2, ["4"])], {"4": self._bug(4)}, NOW)
        assert len(s["candidate_bugs"]) == 1
        assert [k["line"] for k in s["candidate_bugs"][0]["skips"]] == [1, 2]

    def test_closed_but_not_fixed(self):
        s = stale_skips([self._ann(1, ["9"])], {"9": self._bug(9, resolution="INCOMPLETE")}, NOW)
        assert s["candidates"] == []
        assert s["cite_closed"] == 1

    def test_attach_reasons(self):
        listed = [{"test": "dom/media/test/test_a.html",
                   "manifest": "dom/media/test/mochitest.toml"}]
        anns = [{"file": "dom/media/test/mochitest.toml", "section": "test_a.html",
                 "key": "skip-if", "bugs": ["5"]},
                {"file": "dom/media/test/mochitest.toml", "section": "DEFAULT",
                 "key": "skip-if", "bugs": ["6"]},
                {"file": "dom/media/test/mochitest.toml", "section": "test_a.html",
                 "key": "fail-if", "bugs": ["7"]}]
        assert attach_skip_reasons(listed, anns)[0]["bugs"] == ["5", "6"]


def _counts(**kw):
    base = {"running": 0, "partial": 0, "variant_only": 0, "disabled": 0,
            "not_applicable": 0, "not_scheduled": 0, "unknown": 0}
    return {**base, **kw}


class TestBuildView:
    def _raw(self):
        return {
            "fetched_at": "2026-12-04T00:00:00Z",
            "sources": {"test_info": {"date": "2026-12-04"},
                        "wpt_summary": {"date": "2026-11-20T00:00:00Z"}},
            "manifest": {"total": 100, "listed": [],
                         "by_kind": {"mochitest": {"tests": 100, **{
                             p: _counts(running=95, disabled=5) for p in PLATFORMS}}},
                         "by_platform": {p: _counts(running=100 - d, disabled=d)
                                         for p, d in zip(PLATFORMS, (5, 5, 5, 20))}},
            "wpt": {"media-source": {"tests": 100, "listed": [],
                                     "intermittent": {p: 1 for p in PLATFORMS},
                                     "by_platform": {p: _counts(running=100 - d, disabled=d)
                                                     for p, d in zip(PLATFORMS, (0, 0, 0, 30))}}},
        }

    def test_gecko_and_wpt_shares_are_separate(self):
        sc = {s["platform"]: s for s in build_testhealth_view(self._raw())["scorecard"]}
        assert sc["android"]["gecko"]["share"] == 80.0
        assert sc["android"]["wpt"]["share"] == 70.0
        assert sc["linux"]["gecko"]["disabled"] == 5

    def test_missing_sections_are_named(self):
        v = build_testhealth_view(self._raw())
        assert set(v["missing"]) == {"reftests", "stale", "intermittents", "interop", "coverage"}

    def test_stale_source_flagged(self):
        v = build_testhealth_view(self._raw())
        assert v["freshness"]["stale"] == ["wpt_summary"]
        assert v["freshness"]["ages"]["test_info"] == 0

    def test_rows_cover_suites_and_wpt_dirs(self):
        rows = build_testhealth_view(self._raw())["rows"]
        assert [(r["family"], r["name"]) for r in rows] == [
            ("Gecko harness", "mochitest"), ("Web platform tests", "media-source")]
        assert rows[1]["by_platform"]["android"]["share"] == 70.0

    def test_empty_input(self):
        assert build_testhealth_view(None) is None

    def test_source_ages(self):
        assert source_ages({"a": {"date": "2026-11-01"}}, "2026-12-04T00:00:00Z") == {
            "ages": {"a": 33}, "stale": ["a"]}
