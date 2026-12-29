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
    configs_from_tasks,
    gecko_point,
    media_wpt_dirs,
    upsert_point,
    coverage_suites,
    default_share,
    landed_a_disable,
    wpt_conditions,
    disabled_blocks,
    intermittent_kind,
    known_identifiers,
    manifest_meta,
    media_runs,
    parse_task_label,
    parse_variants_yml,
    platform_env,
    split_scoping,
    harness_suites,
    weak_reason,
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
        assert s["webcodecs"]["firefox"] == 0.0 and s["webcodecs"]["safari"] is None
        assert s["webcodecs"]["tests"] == 0
        assert ms["subtests"]["firefox"] == [3, 4]

    def test_wpt_fyi_counts_a_test_without_subtests_as_one(self):
        from reviewstats.testhealth import wpt_fyi_counts
        assert wpt_fyi_counts({"s": "O", "c": [5, 8]}) == [5, 8]
        assert wpt_fyi_counts({"s": "P", "c": [0, 0]}) == [1, 1]
        assert wpt_fyi_counts({"s": "O", "c": [0, 0]}) == [0, 1]
        assert wpt_fyi_counts({"c": [0, 0]}) == [0, 0]
        assert wpt_fyi_counts({"s": "F", "c": [0, 0]}) == [0, 1]
        assert wpt_fyi_counts({"s": "T", "c": [0, 0]}) == [0, 1]

    def test_edge_counts_as_another_engine(self):
        res = {"firefox": {"/d/a.html": [0, 1], "/d/b.html": [0, 1]},
               "chrome": {"/d/a.html": [1, 1], "/d/b.html": [1, 1]},
               "safari": {"/d/a.html": [1, 1], "/d/b.html": [1, 1]},
               "edge": {"/d/a.html": [1, 1], "/d/b.html": [0, 1]}}
        d = interop_by_dir(res, ["d"])["d"]
        assert d["edge"] == 50.0 and d["firefox_only_tests"] == ["/d/a.html"]

    def test_counts_cover_each_run_as_wpt_fyi_does(self):
        res = {"firefox": {"/d/a.html": [1, 1], "/d/x.html": [0, 9]},
               "chrome": {"/d/a.html": [1, 1]}, "safari": {"/d/a.html": [1, 1]}}
        d = interop_by_dir(res, ["d"])["d"]
        assert d["subtests"]["firefox"] == [1, 10] and d["firefox"] == 10.0
        assert d["tests"] == 1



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
        # An area no build executes is listed apart, not ranked lowest.
        assert s["never_run_areas"] == ["eme"]
        assert list(s["areas"]) == ["(top-level)"]
        assert [f["path"] for f in s["low_coverage"]] == ["dom/media/eme/B.cpp"]
        assert s["low_coverage_count"] == 1



_VARIANTS_YML = """
---
no-fission:
    description: "{name} without fission enabled"
    suffix: "nofis"
    mozinfo: "fission"
media-engine-compatible:
    suffix: "wmfme"
    mozinfo: "wmfme"
    merge:
        mozharness:
            extra-options:
                - "--setpref=media.wmf.media-engine.enabled=2"
        env:
            MOZHARNESS_TEST_TAG:
                - "media-engine-compatible"
media-gpu:
    suffix: "mda-gpu"
    mozinfo: "mda_gpu"
    merge:
        env:
            MOZHARNESS_TEST_TAG:
                - "media-gpu"
wr-dc0:  # comment on the header
    suffix: "wr-dc0"
eme-signed:
    suffix: "emesigned"
"""

_LABELS = [
    "test-linux2404-64-qr/debug-mochitest-media-nofis-1",
    "test-linux2404-64-qr/opt-mochitest-media-nofis",
    "test-linux2404-64-qr/debug-reftest-1",
    "test-linux2404-64-qr/debug-web-platform-tests-3",
    "test-linux2404-64-asan-qr/opt-mochitest-media",
    "test-windows11-64-24h2/debug-mochitest-media-2",
    "test-windows11-64-24h2/opt-mochitest-media-wmfme",
    "test-windows11-64-24h2/opt-mochitest-media-mda-gpu",
    "test-windows11-64-24h2/debug-reftest-wr-dc0-1",
    "test-windows11-64-24h2/debug-reftest-1",
    "test-windows11-64-24h2/opt-reftest-1",
    "test-windows11-32-24h2/opt-mochitest-media",
    "test-windows11-64-24h2/opt-web-platform-tests-eme-emesigned",
    "test-macosx1500-aarch64/debug-mochitest-media",
    "test-macosx1500-aarch64/debug-crashtest",
    "test-android-em-14-x86_64-qr/debug-geckoview-mochitest-media-1",
    "test-android-em-14-x86_64-qr/debug-geckoview-reftest-1",
    "test-android-em-14-x86_64-qr/debug-geckoview-crashtest-1",
    "test-android-em-14-x86_64-qr/debug-geckoview-web-platform-tests-1",
    "test-windows11-64-24h2/opt-unknown-suite",
    "test-windows11-64-24h2/opt-mochitest-media-nosuchvariant",
]


@pytest.fixture(scope="module")
def variants():
    return parse_variants_yml(_VARIANTS_YML)


@pytest.fixture(scope="module")
def configs(variants):
    return configs_from_tasks(_LABELS, variants)


def _cfgs(configs, platform, suite, tags=frozenset()):
    return run_configs(configs, platform, {suite}, tags)


class TestCIConfigs:
    def test_variants_yml(self, variants):
        assert variants["nofis"]["mozinfo"] == "fission"
        assert variants["wmfme"]["tags"] == ["media-engine-compatible"]
        assert variants["mda-gpu"] == {"name": "media-gpu", "mozinfo": "mda_gpu",
                                       "tags": ["media-gpu"]}
        assert "wr-dc0" in variants  # a header with a trailing comment

    def test_task_label(self, variants):
        assert parse_task_label("test-windows11-64-24h2/opt-mochitest-media-wmfme",
                                variants) == {"platform_key": "windows11-64-24h2",
                                              "build": "opt", "suite": "mochitest-media",
                                              "variants": ["wmfme"]}
        assert parse_task_label("test-android-em-14-x86_64-qr/debug-geckoview-reftest-1",
                                variants)["suite"] == "reftest"
        assert parse_task_label("test-x/opt-mochitest-media-nosuchvariant", variants) is None
        assert parse_task_label("build-linux64/opt", variants) is None

    def test_platform_env_wpt_version_matches_ci_run_info(self):
        v = lambda key: platform_env(key)[2]["version"]  # noqa: E731
        assert v("linux2404-64-shippable") == "Ubuntu 24.04"
        assert v("macosx1500-aarch64-shippable") == "OS X 15.3"
        assert v("macosx1015-64-shippable-qr") == "OS X 10.15.7"
        assert v("windows11-64-25h2-shippable") == "10.0.26200"
        assert v("android-em-14-x86_64-shippable") == "14"

    def test_platform_env(self):
        assert platform_env("linux2204-64-wayland-shippable")[2]["display"] == "wayland"
        assert platform_env("windows11-32-24h2")[2]["bits"] == 32
        assert platform_env("macosx1500-aarch64")[2]["os_version"] == "15.30"
        assert platform_env("android-em-14-x86_64-qr")[2]["fission"] is False
        assert platform_env("linux2404-64-asan-qr") is None

    def test_sanitizer_and_unknown_labels_are_dropped(self, configs):
        assert not any("asan" in c["name"] for c in configs)
        assert {c["suite"] for c in configs} >= {"mochitest-media", "reftest"}

    def test_nofis_turns_fission_off(self, configs):
        (c,) = [c for c in _cfgs(configs, "linux", "mochitest-media") if c["build"] == "debug"]
        assert c["variant"] == "nofis" and c["env"]["fission"] is False

    def test_tag_restricted_variant_runs_only_tagged_tests(self, configs):
        plain = {c["variant"] for c in _cfgs(configs, "win", "mochitest-media")}
        tagged = {c["variant"] for c in _cfgs(configs, "win", "mochitest-media",
                                               frozenset({"media-engine-compatible"}))}
        assert "wmfme" not in plain and "mda-gpu" not in plain
        assert "wmfme" in tagged

    def test_eme_signed_sets_run_info(self, configs):
        (c,) = _cfgs(configs, "win", "web-platform-tests-eme")
        assert c["env"]["vmpSigned"] is True

    def test_suites_per_kind(self):
        assert harness_suites("mochitest", "media") == {"mochitest-media"}
        assert harness_suites("mochitest") == {"mochitest-plain"}
        assert harness_suites("browser", "media-bc") == {"mochitest-browser-media"}
        assert harness_suites("wpt", wpt_dir="encrypted-media") == {"web-platform-tests-eme"}


class TestClassify:
    def test_states(self):
        assert classify([]) == "not_scheduled"
        assert classify([(None, "run"), (None, "skip")]) == "partial"
        assert classify([(None, "run")]) == "running"
        assert classify([(None, "skip"), ("wmfme", "run")]) == "variant_only"
        assert classify([(None, "na"), ("x", "na")]) == "not_applicable"
        assert classify([(None, "na"), (None, "skip")]) == "disabled"

    def test_run_if_variant_test_runs_in_its_variant(self, configs):
        # test_eme_mfcdm_*: run-if = wmfme. The first eval found these read as disabled.
        tags = frozenset({"media-engine-compatible"})
        assert platform_state([], ["wmfme"], _cfgs(configs, "win", "mochitest-media", tags)) \
            == "variant_only"
        assert platform_state([], ["wmfme"], _cfgs(configs, "mac", "mochitest-media", tags)) \
            == "not_applicable"

    def test_skip_without_mda_gpu_runs_on_hardware(self, configs):
        cfgs = _cfgs(configs, "win", "mochitest-media", frozenset({"media-gpu"}))
        assert platform_state(["!mda_gpu"], [], cfgs) == "variant_only"

    def test_linux_media_mochitests_run_only_in_nofis(self, configs):
        # CI has no default-configuration mochitest-media task on Linux.
        assert platform_state([], [], _cfgs(configs, "linux", "mochitest-media")) \
            == "variant_only"

    def test_platform_scoped_test_is_not_applicable_elsewhere(self, configs):
        assert platform_state([], ["os == 'android'"],
                              _cfgs(configs, "mac", "mochitest-media")) == "not_applicable"
        assert platform_state([], ["os == 'android'"],
                              _cfgs(configs, "android", "mochitest-media")) == "running"

    def test_skip_on_32_bit_is_partial(self, configs):
        assert platform_state(["os == 'win' && bits == 32"], [],
                              _cfgs(configs, "win", "mochitest-media")) == "partial"

    def test_webrtc_builds(self, configs):
        # 59 dom/media tests carry skip-if = !webrtc; Firefox builds have it.
        assert platform_state(["!webrtc"], [], _cfgs(configs, "mac", "mochitest-media")) \
            == "running"

    def test_disabled(self, configs):
        assert platform_state(["os == 'android'"], [],
                              _cfgs(configs, "android", "mochitest-media")) == "disabled"

    def test_not_scheduled(self, configs):
        assert platform_state([], [], _cfgs(configs, "android", "mochitest-browser-media")) \
            == "not_scheduled"

    def test_unparseable_is_unknown(self, configs):
        assert platform_state(["os =="], [], _cfgs(configs, "mac", "mochitest-media")) \
            == "unknown"

    def test_reftest_sandbox_names(self, configs):
        assert platform_state(["Android"], [], _cfgs(configs, "android", "reftest"),
                              reftest=True) == "disabled"
        assert platform_state(["cocoaWidget"], [], _cfgs(configs, "mac", "crashtest"),
                              reftest=True) == "disabled"
        assert platform_state(["winWidget&&isDebugBuild"], [],
                              _cfgs(configs, "win", "reftest"), reftest=True) == "partial"

    def test_share_excludes_scoped_away_and_unscheduled(self):
        counts = {"running": 8, "partial": 1, "variant_only": 1, "disabled": 2,
                  "not_applicable": 5, "not_scheduled": 3, "unknown": 0}
        assert counted_total(counts) == 12
        assert run_share(counts) == 83.3


def _artifact_entry(test, manifest="dom/media/test/mochitest.toml", **conds):
    return {"test": test, "manifest": [manifest], **conds}


class TestSummarizeManifestTests:
    def test_counts_and_lists(self, configs):
        tests = [
            _artifact_entry("dom/media/test/test_a.html", **{"skip-if": "os == 'android'"}),
            _artifact_entry("dom/media/test/test_b.html"),
            _artifact_entry("dom/media/test/test_c.html", **{"skip-if": "true"}),
            _artifact_entry("dom/media/test/test_w.html", **{"run-if": "wmfme"}),
            _artifact_entry("dom/media/tests/crypto/t.html"),
            _artifact_entry("dom/media/webrtc/t.html"),
            _artifact_entry("dom/media/test/perf.js", manifest="dom/media/test/perftest.toml"),
            _artifact_entry("dom/media/test/b.js", manifest="dom/media/test/browser.toml"),
        ]
        metas = {"dom/media/test/mochitest.toml": manifest_meta(
            '[DEFAULT]\nsubsuite = "media"\n\n["test_w.html"]\ntags = "media-engine-compatible"\n')}
        s = summarize_manifest_tests(tests, configs, metas)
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

    def test_reports_os_versions_no_config_models(self, configs):
        s = summarize_manifest_tests([_artifact_entry(
            "dom/media/test/a.html", **{"skip-if": "os == 'mac' && os_version == '14.70'"})],
            configs, {})
        assert s["unknown_os_versions"] == ["14.70"]

    def test_unknown_identifiers(self, configs):
        assert unknown_identifiers(["swgl && os == 'win'", "foo"],
                                   known_identifiers(configs)) == {"foo"}

    def test_manifest_meta(self):
        meta = manifest_meta('[DEFAULT]\nsubsuite = "media"\ntags = "a b"\n'
                             '["x.html"]\ntags = "media-gpu"  # why\n')
        assert meta == {"subsuite": "media", "subsuites": {},
                        "tags": {"DEFAULT": {"a", "b"}, "x.html": {"media-gpu"}}}

    def test_section_subsuite_moves_the_test_to_another_task(self):
        from reviewstats.testhealth import gecko_task_entries
        text = ('[DEFAULT]\nsubsuite = "media"\n\n["a.html"]\n\n'
                '["b.html"]\nsubsuite = "speech-recognition"\n')
        m = "dom/media/webspeech/recognition/test/mochitest.toml"
        tests = [{"test": f"dom/media/webspeech/recognition/test/{n}", "manifest": [m]}
                 for n in ("a.html", "b.html")]
        (e,) = gecko_task_entries(tests, {m: manifest_meta(text)})
        assert e["test"].endswith("a.html") and e["task"] == "mochitest-media"
        # The directory is not built on Android.
        assert e["run_if"] == ["(os != 'android')"]

    def test_wpt_crashtests_and_foreign_dir_disables(self):
        from reviewstats.testhealth import (drop_foreign_dir_disables, is_wpt_crashtest,
                                            wpt_task_entries)
        assert is_wpt_crashtest("webcodecs/imagedecoder-zero-length-crash.https.html")
        assert is_wpt_crashtest("webcodecs/crashtests/a.html")
        assert not is_wpt_crashtest("webcodecs/videoFrame-close.any.js")
        summary = {"encrypted-media": {"disabled": [["os == 'mac'", "bug 1"]],
                                       "_tests": {}}}
        fixed = drop_foreign_dir_disables(summary, {"encrypted-media": "tags: [eme]\n"})
        assert "disabled" not in fixed["encrypted-media"]
        kept = drop_foreign_dir_disables(summary, {"encrypted-media": "disabled:\n  if os == 'mac': bug\n"})
        assert kept["encrypted-media"]["disabled"]
        es = wpt_task_entries(fixed, {"webcodecs": ["webcodecs/a-crash.html", "webcodecs/b.any.js"],
                                      "encrypted-media": ["encrypted-media/c.html"]})
        assert [e["test"] for e in es] == ["encrypted-media/c.html", "webcodecs/b.any.js"]
        assert es[0]["wpt"][1] == []


class TestReftests:
    def test_includes(self):
        text = "skip-if(Android) include ../sub/reftest.list\n# include x.list\n"
        assert reftest_includes(text, "dom/media/test/reftest/reftest.list") == [
            "dom/media/test/sub/reftest.list"]

    def test_include_skip_applies_to_child(self, configs):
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
        s = summarize_reftests(list(tests.values()), configs)
        assert s["by_platform"]["android"]["disabled"] == 2
        assert s["by_platform"]["win"]["disabled"] == 1
        assert s["by_platform"]["mac"]["disabled"] == 1  # mac runs crashtests only here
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
    @pytest.fixture(autouse=True)
    def _configs(self, variants):
        labels = [f"test-{p}/{b}-{s}" for p in (
            "linux2404-64", "windows11-64-24h2", "macosx1500-aarch64", "android-em-14-x86_64-qr")
            for b in ("opt", "debug") for s in ("web-platform-tests", "web-platform-tests-eme")]
        labels.append("test-macosx1500-aarch64/opt-web-platform-tests-eme-emesigned")
        self.configs = configs_from_tasks(labels, variants)

    def _s(self):
        return summarize_wpt_metadata(_WPT_SUMMARY, _WPT_FILES, self.configs)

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
        assert set(v["missing"]) == {"reftests", "stale", "intermittents", "interop", "coverage",
                                    "coverage_depth", "regressions", "fuzz"}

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

    def test_old_wpt_fyi_runs_are_not_flagged(self):
        out = source_ages({"interop": {"date": "2026-11-01"}}, "2026-12-04T00:00:00Z")
        assert out == {"ages": {"interop": 33}, "stale": []}


class TestEval2Fixes:
    """Findings of the second independent eval, each pinned by a test."""

    def test_fuzzy_annotation_does_not_hide_the_test(self):
        # `fuzzy(0-1,0-10)` used to leave "fuzzy(0-1," as the test type, so
        # the line was dropped and the test was not counted.
        rows = parse_reftest_lists({"dom/media/test/reftest/reftest.list":
                                    "fuzzy(0-1,0-10) fuzzy-if(winWidget,0-2,0-5) "
                                    "skip-if(Android) == a.webm a.png\n"})
        assert [(r["test"], r["skip_if"]) for r in rows] == [
            ("dom/media/test/reftest/a.webm", ["Android"])]

    def test_negated_skip_if_is_scoping(self):
        assert split_scoping(["!winWidget", "Android", "!cocoaWidget||!isDebugBuild"]) == (
            ["Android"], ["winWidget", "cocoaWidget && isDebugBuild"])

    def test_scoped_reftest_is_not_a_loss_elsewhere(self, configs):
        rows = parse_reftest_lists({"dom/media/test/reftest/reftest.list":
                                    "skip-if(!winWidget) == w.webm w.png\n"})
        s = summarize_reftests(rows, configs)
        assert s["by_platform"]["mac"]["disabled"] == 0
        assert s["by_platform"]["android"]["not_applicable"] == 1

    def test_multi_annotation_reftest_line_is_ambiguous(self):
        anns = skip_annotations("fuzzy-if(Android,0-1,0-2) skip-if(winWidget) == a b "
                                "# bug 1234567\nskip-if(Android) == c d # bug 7654321\n",
                                "dom/media/test/reftest/reftest.list")
        assert [a["ambiguous"] for a in anns if a["key"] == "skip-if"] == [True, False]

    def test_weak_reasons(self):
        fixed = {"summary": "Crash in Foo"}
        assert weak_reason({"ambiguous": False}, fixed) is None
        assert "several annotations" in weak_reason({"ambiguous": True}, fixed)
        assert "disabling" in weak_reason({}, {"summary": "Add tests for HEVC"})

    def test_skip_with_one_open_bug_is_not_a_lead(self):
        bug = lambda i, st: {"id": i, "status": st, "resolution": "FIXED" if st != "NEW" else "",
                             "summary": "Crash in Foo", "creation_time": "2020-01-01T00:00:00Z",
                             "last_change_time": "2021-01-01T00:00:00Z"}
        anns = [{"file": "m.toml", "line": 1, "section": "t", "key": "skip-if",
                 "cond": "true", "bugs": ["1111111", "2222222"], "ambiguous": False}]
        bugs = {"1111111": bug(1111111, "RESOLVED"), "2222222": bug(2222222, "NEW")}
        assert stale_skips(anns, bugs, NOW)["candidates"] == []

    @pytest.mark.parametrize("summary,kind", [
        ("Intermittent dom/media/test/test_seek.html | Test timed out", "test"),
        ("Intermittent Assertion failure: mState == X, at MediaDecoder.cpp", "crash"),
        ("Intermittent ... SUMMARY: AddressSanitizer: heap-use-after-free", "crash"),
        ("Intermittent application crashed [@ mozilla::MediaFormatReader]", "crash"),
    ])
    def test_intermittent_kind(self, summary, kind):
        assert intermittent_kind(summary) == kind

    def test_dom_media_tests_is_webrtc_scope(self):
        assert not in_playback_scope("dom/media/tests/crypto/test_x.html")

    def test_condition_free_variant_only_is_not_listed(self, configs):
        s = summarize_manifest_tests(
            [_artifact_entry("dom/media/test/test_b.html")], configs,
            {"dom/media/test/mochitest.toml": {"subsuite": "media", "tags": {}}})
        assert s["by_platform"]["linux"]["variant_only"] == 1
        assert s["listed"] == []

    def test_media_runs(self, configs):
        runs = media_runs(configs)
        linux = [(e["suite"], e["variant"], e["builds"]) for e in runs["linux"]]
        assert ("mochitest-media", "nofis", ["debug", "opt"]) in linux
        assert not any(s == "mochitest-media" and v is None for s, v, _ in linux)
        assert any(e["variant"] == "mda-gpu" for e in runs["win"])

    def test_disabled_blocks(self):
        t = lambda n, p: {"test": n, "manifest": "m.toml", "kind": "mochitest",
                          "skip_if": ["os == 'android'"], "bugs": [str(n)],
                          "states": {"android": p, "linux": "running"}}
        listed = [t(1, "disabled"), t(2, "disabled"), t(3, "disabled"), t(4, "running")]
        assert disabled_blocks(listed) == [{
            "manifest": "m.toml", "kind": "mochitest", "skip_if": ["os == 'android'"],
            "platforms": ["android"], "bugs": ["1", "2", "3"], "tests": 3}]
        assert disabled_blocks(listed[:2]) == []


class TestEval3Fixes:
    """Findings of the third independent eval, each pinned by a test."""

    def test_run_if_wins_over_skip_if(self, configs):
        # test_hw_video_decoding: skip-if !mda_gpu, run-if os == 'win'. On
        # Linux it is scoped away, not disabled.
        cfgs = _cfgs(configs, "mac", "mochitest-media")
        assert platform_state(["!mda_gpu"], ["os == 'win'"], cfgs) == "not_applicable"

    def test_not_equal_skip_if_is_scoping_in_toml(self, configs):
        s = summarize_manifest_tests(
            [_artifact_entry("dom/media/test/test_gv.html", **{"skip-if": "os != 'android'"})],
            configs, {"dom/media/test/mochitest.toml": {"subsuite": "media", "tags": {}}})
        assert s["by_platform"]["mac"]["disabled"] == 0
        assert s["by_platform"]["mac"]["not_applicable"] == 1
        assert s["by_platform"]["android"]["running"] == 1

    def test_scoping_combines_with_run_if(self):
        assert split_scoping(["os != 'android'", "debug"]) == (["debug"], ["os == 'android'"])

    @pytest.mark.parametrize("bug,why", [
        ({"summary": "Crash in Foo", "whiteboard": "[stockwell disabled]"}, "stockwell"),
        ({"summary": "Crash in Foo", "landed_disable": True}, "landed"),
        ({"summary": "Intermittent test_x.html | timed out"}, "intermittent"),
    ])
    def test_disabling_fixes_are_weak(self, bug, why):
        assert why in weak_reason({}, bug)

    def test_landing_comment_detection(self):
        assert landed_a_disable(["Pushed by a@b.c:\nhttps://hg.mozilla.org/x/rev/1\n"
                                 "Disable test_loop.html in wmfme. r=me"])
        assert not landed_a_disable(["Disable it please"])  # not a landing
        assert not landed_a_disable(["Pushed by a@b.c:\nFix the race. r=me"])

    def _bug(self, i, status, changed, resolved=None):
        return {"id": i, "status": status, "resolution": "FIXED" if status == "RESOLVED" else "",
                "summary": "Crash in Foo", "creation_time": "2010-01-01T00:00:00Z",
                "last_change_time": changed, "cf_last_resolved": resolved}

    def test_fixed_age_uses_resolution_date(self):
        anns = [{"file": "m.toml", "line": 1, "section": "t", "key": "skip-if",
                 "cond": "true", "bugs": ["1111111"], "ambiguous": False}]
        bugs = {"1111111": self._bug(1111111, "RESOLVED", "2025-12-04T00:00:00Z",
                                     "2016-12-04T00:00:00Z")}
        (c,) = stale_skips(anns, bugs, NOW)["candidates"]
        assert c["closed_days"] > 3650

    def test_dormant_open_bug(self):
        anns = [{"file": "m.toml", "line": n, "section": f"t{n}", "key": "skip-if",
                 "cond": "os == 'android'", "bugs": ["1232305"], "ambiguous": False}
                for n in (1, 2)]
        bugs = {"1232305": self._bug(1232305, "NEW", "2019-12-06T00:00:00Z")}
        s = stale_skips(anns, bugs, NOW)
        assert s["dormant_skips"] == 2
        assert s["dormant_bugs"][0]["bug"] == 1232305
        recent = {"1232305": self._bug(1232305, "NEW", "2026-11-01T00:00:00Z")}
        assert stale_skips(anns, recent, NOW)["dormant_skips"] == 0

    def test_wpt_rows_are_not_blanket_skips(self):
        t = lambda n: {"test": n, "manifest": "webvtt", "kind": "wpt", "skip_if": [],
                       "bugs": [], "states": {"linux": "disabled"}}
        assert disabled_blocks([t(1), t(2), t(3)]) == []

    def test_default_share(self):
        c = {"running": 10, "partial": 0, "variant_only": 30, "disabled": 0,
             "not_applicable": 0, "not_scheduled": 0, "unknown": 0}
        assert run_share(c) == 100.0 and default_share(c) == 25.0

    def test_coverage_suites(self, variants):
        labels = ["test-linux2404-64-ccov/opt-mochitest-plain-1",
                  "test-linux2404-64-ccov/opt-mochitest-browser-media",
                  "test-windows11-64-24h2-ccov/opt-mochitest-media-wmfme-1",
                  "test-windows11-64-24h2/opt-mochitest-media"]
        assert coverage_suites(labels, variants) == {
            "linux": {"mochitest-browser-media": ["default"]},
            "win": {"mochitest-media": ["wmfme"]}}

    def test_wpt_conditions(self):
        assert wpt_conditions(_WPT_SUMMARY, ["encrypted-media"]) == [
            "verify", '(os == "mac") and not vmpSigned', '(os == "linux")']


class TestReview1:
    """The first review of the page by the team lead."""

    def test_media_wpt_dirs_come_from_moz_build(self):
        text = ('with Files("tests/media-source/**"):\n'
                '    BUG_COMPONENT = ("Core", "Audio/Video: Playback")\n'
                'with Files("tests/webaudio/**"):\n'
                '    BUG_COMPONENT = ("Core", "Web Audio")\n'
                'with Files("tests/fetch/**"):\n'
                '    BUG_COMPONENT = ("Core", "DOM: Networking")\n'
                'with Files("tests/mediacapture-record/**"):\n'
                '    BUG_COMPONENT = ("Core", "Audio/Video: Recording")\n')
        dirs = media_wpt_dirs(text)
        assert dirs["media-source"] == "Audio/Video: Playback"
        assert dirs["mediacapture-record"] == "Audio/Video: Recording"
        assert "fetch" not in dirs
        assert "html/semantics/embedded-content/media-elements" in dirs  # filed under DOM

    def test_trend_point(self):
        c = lambda **kw: {"running": 0, "partial": 0, "variant_only": 0, "disabled": 0,
                          "not_applicable": 0, "not_scheduled": 0, "unknown": 0, **kw}
        manifest = {"by_platform": {p: c(running=8, variant_only=1, disabled=1) for p in PLATFORMS}}
        reftests = {"by_platform": {p: c(running=10) for p in PLATFORMS}}
        pt = gecko_point("2026-12-01", "abc", manifest, reftests)
        assert pt["platforms"]["linux"] == {"share": 95.0, "default_share": 90.0,
                                            "disabled": 1, "counted": 20}

    def test_upsert_point(self):
        h = upsert_point([{"date": "2026-12-01", "v": 1}, {"date": "2026-11-01"}],
                         {"date": "2026-12-01", "v": 2})
        assert [x["date"] for x in h] == ["2026-11-01", "2026-12-01"] and h[1]["v"] == 2


class TestRobustness:
    @staticmethod
    def _tree(path_cov):
        root = {"children": {}}
        for path, cov in path_cov.items():
            node = root
            *dirs, leaf = path.split("/")
            for d in dirs:
                node = node["children"].setdefault(d, {"children": {}})
            node["children"][leaf] = {"coverage": cov}
        return root

    def test_coverage_depth_counts_crash_only_and_single_suite_lines(self):
        from reviewstats.testhealth import coverage_depth
        f = "dom/media/mp4/Box.cpp"
        trees = [
            ("all", self._tree({f: [1, 1, 1, 1]})),
            ("crashtest", self._tree({f: [1, 1, 0, -1]})),
            ("gtest", self._tree({f: [0, 1, 1, -1]})),
            ("mochitest-media", self._tree({f: [0, 1, 0, -1]})),
        ]
        d = coverage_depth(trees)
        # Line 0: crash test only. Line 2: gtest only. Line 1: three suites.
        assert d["total"]["covered"] == 3
        assert d["total"]["no_check"] == 1
        assert d["total"]["one_suite"] == 2
        assert d["sole_suite"] == {"crashtest": 1, "gtest": 1}
        assert d["areas"]["mp4"]["no_check_pct"] == 33.3
        assert d["no_check_files"] == [{"path": f, "covered": 3, "no_check": 1}]

    def test_area_without_its_suite_file_is_flagged_and_left_out(self):
        from reviewstats.testhealth import coverage_depth
        f = "dom/media/webcodecs/VideoDecoder.cpp"
        d = coverage_depth([("crashtest", self._tree({f: [1, 1]}))])
        assert d["areas"]["webcodecs"]["missing_suite"] == "web-platform-tests-webcodecs"
        assert d["total"]["covered"] == 0 and d["no_check_files"] == []
        d = coverage_depth([("crashtest", self._tree({f: [1, 1]})),
                            ("web-platform-tests-webcodecs", self._tree({f: [0, 1]}))])
        assert "missing_suite" not in d["areas"]["webcodecs"] and d["total"]["no_check"] == 1

    def test_coverage_depth_skips_test_and_out_of_scope_code(self):
        from reviewstats.testhealth import coverage_depth
        d = coverage_depth([("gtest", self._tree({
            "dom/media/gtest/TestX.cpp": [1], "dom/media/webrtc/X.cpp": [1]}))])
        assert d["total"]["covered"] == 0

    def test_fix_commits_reads_only_pulsebot(self):
        from reviewstats.testhealth import fix_commits
        url = "https://github.com/mozilla-firefox/firefox/commit/"
        got = fix_commits([
            {"creator": "pulsebot@bmo.tld", "text": f"Pushed by x:\n{url}48dd42a10d8e\n"},
            {"creator": "someone@example.com", "text": f"see {url}aaaaaaaaaaaa"},
            {"creator": "pulsebot@bmo.tld", "text": f"{url}48dd42a10d8e {url}56fabac86fa6"},
        ])
        assert got == ["48dd42a10d8e", "56fabac86fa6"]

    @pytest.mark.parametrize("path,want", [
        ("dom/media/test/test_seek.html", True),
        ("dom/media/gtest/TestH264.cpp", True),
        ("dom/media/mediasource/test/mochitest.toml", True),
        ("testing/web-platform/tests/media-source/a.html", True),
        ("dom/media/test/crashtests/123.html", True),
        ("dom/media/MediaDecoder.cpp", False),
        ("third_party/rust/foo/Cargo.toml", False),
        ("testing/web-platform/meta/webcodecs/a.html.ini", False),
        ("modules/libpref/init/StaticPrefList.yaml", False),
    ])
    def test_is_test_path(self, path, want):
        from reviewstats.testhealth import is_test_path
        assert is_test_path(path) is want

    @pytest.mark.parametrize("bug,want", [
        ({"keywords": ["intermittent-failure"]}, "ci"),
        ({"keywords": ["perf-alert"]}, "ci"),
        ({"summary": "Perma failing test_x"}, "ci"),
        ({"summary": "[Late Beta] Perma win reftest x"}, "ci"),
        ({"summary": "Adjust WPT expectation of a.html"}, "ci"),
        ({"summary": "Firefox fails to build with x"}, "build"),
        ({"summary": "undefined reference to 'RGBToUVMatrixRow_NEON'"}, "build"),
        ({"summary": "Stack buffer overflow in [@ H265::Parse]", "creator": "bugmon@mozilla.tld"}, "fuzzing"),
        ({"summary": "ThreadSanitizer: data race [@ get]"}, "fuzzing"),
        ({"summary": "Assertion failure: x, at y"}, "fuzzing"),
        ({"whiteboard": "[bugmon:bisected,confirmed]"}, "fuzzing"),
        ({"cf_crash_signature": "[@ Foo]"}, "crash"),
        ({"summary": "Video freezes"}, "report"),
    ])
    def test_regression_found_by(self, bug, want):
        from reviewstats.testhealth import regression_found_by
        assert regression_found_by(bug) == want

    def test_summarize_regressions(self):
        from reviewstats.testhealth import summarize_regressions
        bugs = [
            {"id": 1, "resolution": "FIXED", "keywords": ["intermittent-failure"]},
            {"id": 2, "resolution": "FIXED", "summary": "a"},
            {"id": 3, "resolution": "FIXED", "summary": "b", "cf_crash_signature": "[@ x]"},
            {"id": 4, "resolution": "FIXED", "summary": "c"},
            {"id": 5, "resolution": "", "summary": "open"},
            {"id": 6, "resolution": "DUPLICATE", "summary": "dupe"},
            {"id": 7, "resolution": "FIXED", "summary": "fails to build on BSD"},
        ]
        files = {"2": ["dom/media/A.cpp", "dom/media/test/test_a.html"],
                 "3": ["dom/media/B.cpp"], "4": None}
        s = summarize_regressions(bugs, files)
        assert s["filed"] == 6 and s["escaped"] == 4 and s["fixed"] == 3
        assert s["found_by"] == {"ci": 1, "report": 3, "crash": 1, "build": 1}
        assert (s["with_test"], s["without_test"], s["unknown"]) == (1, 1, 1)
        assert s["with_test_pct"] == 50.0
        assert [b["id"] for b in s["without_list"]] == [3]

    def test_fuzz_targets_skips_the_macro_definition(self):
        from reviewstats.testhealth import fuzz_targets
        text = ("#define MOZ_MEDIA_FUZZER(_name) \\\n"
                "  MOZ_FUZZING_INTERFACE_RAW(nullptr, FuzzingRunMedia##_name, Media##_name);\n"
                "MOZ_MEDIA_FUZZER(MP4);\n")
        other = "MOZ_FUZZING_INTERFACE_RAW(Init, Run,\n                          StunParser);"
        got = fuzz_targets({"a.cpp": text, "b.cpp": other, "c.cpp": None})
        assert got == [{"name": "MediaMP4", "path": "a.cpp"}, {"name": "StunParser", "path": "b.cpp"}]


class TestMutation:
    def test_summarize_mutation_states(self):
        from reviewstats.testhealth import summarize_mutation
        r = lambda line, res: {"path": "a.cpp", "function": f"F{line}", "line": line,
                               "mutant": "m", "result": res}
        recs = [r(1, "killed"), r(1, "timeout"),
                r(2, "survived"), r(2, "survived"),
                r(3, "killed"), r(3, "survived"),
                r(4, "survived"), r(5, "invalid"),
                r(6, "survived"), r(7, "flaky"), r(7, "survived")]
        reached = {("a.cpp", 2): True, ("a.cpp", 4): False, ("a.cpp", 7): True}
        s = summarize_mutation(recs, reached, "x")
        st = {row["line"]: row["state"] for row in s["rows"]}
        assert st == {1: "tested", 2: "pseudo", 3: "partial", 4: "untested",
                      5: "invalid", 6: "unknown", 7: "pseudo"}
        # Only reached functions with a valid mutant count in the share.
        assert s["functions"] == 4 and s["survived"] == 2 and s["survived_pct"] == 50.0
        assert s["invalid"] == 1 and s["flaky"] == 1

    def test_overloads_are_separate_functions(self):
        from reviewstats.testhealth import summarize_mutation
        recs = [{"path": "a.cpp", "function": "Parse", "line": 10, "mutant": "m", "result": "killed"},
                {"path": "a.cpp", "function": "Parse", "line": 30, "mutant": "m", "result": "survived"}]
        s = summarize_mutation(recs, {("a.cpp", 10): True, ("a.cpp", 30): True}, "x")
        assert s["counts"]["tested"] == 1 and s["counts"]["pseudo"] == 1


class TestMutationPilot:
    def _mod(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mp", "tools/mutation_pilot.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_functions_and_mutants(self):
        m = self._mod()
        text = ("namespace mozilla {\n"
                "/* static */ Result<uint8_t, nsresult> H264::Read(\n"
                "    BitReader& aBr) {\n  return 1;\n}\n\n"
                "bool H264::Has(int a) {\n  return a;\n}\n"
                "H264::H264() {\n  x = 1;\n}\n"
                "void Do() {\n  y();\n}\n")
        fns = m.functions(text)
        assert [(f["name"], f["ret"]) for f in fns] == [
            ("H264::Read", "Result<uint8_t, nsresult>"), ("H264::Has", "bool"), ("Do", "void")]
        assert [x[0] for x in m.mutants(fns[0])] == ["return Err", "return Ok"]
        assert m.mutants(fns[0])[1][1] == "  return uint8_t{};"
        assert m.mutants({"ret": "Result<Ok, MediaResult>"})[1][1] == "  return Ok();"
        assert m.classify(None, "TEST_START") == "timeout"
        assert m.classify(1, "error: no build") == "invalid"


class TestMediaTasks:
    @staticmethod
    def _cfg(name, platform, suite, variant=None, tags=(), **env):
        from reviewstats.testhealth import _BASE_ENV
        os_ = {"linux": "linux", "win": "win", "mac": "mac", "android": "android"}[platform]
        e = {**_BASE_ENV, "os": os_, "os_version": "1", "arch": "x86_64", "processor": "x86_64",
             "bits": 64, "debug": True, "opt": False, "fission": True, **env}
        lb = f"test-{name}/debug-{suite}" + (f"-{variant}" if variant else "")
        return {"platform": platform, "name": name, "build": "debug", "suite": suite,
                "variant": variant, "tags": list(tags), "labels": [lb], "env": e}

    @staticmethod
    def _entry(test, skip_if=(), run_if=(), task="mochitest-media", tags=()):
        return {"test": test, "task": task, "tags": frozenset(tags),
                "skip_if": list(skip_if), "run_if": list(run_if)}

    def test_platform_group_splits_macos(self):
        from reviewstats.testhealth import platform_group
        assert platform_group({"platform": "mac", "name": "macosx1015-64"}) == "mac1015"
        assert platform_group({"platform": "mac", "name": "macosx1500-aarch64"}) == "mac"
        assert platform_group({"platform": "linux", "name": "linux2404-64"}) == "linux"

    def test_variants_only_task_counts_as_not_scheduled(self):
        from reviewstats.testhealth import summarize_tasks
        cfgs = [self._cfg("linux2404-64", "linux", "mochitest-media", "nofis", fission=False)]
        out = summarize_tasks([self._entry("a.html"), self._entry("b.html")], cfgs)
        x = out["groups"]["linux"]["tasks"]["mochitest-media"]
        assert x["state"] == "variants_only" and x["not_scheduled"] == 2 and x["rate"] == 0.0
        assert x["only_variant"] == 2
        assert x["jobs"][0]["vs_normal"] == 2
        assert out["groups"]["linux"]["tasks"]["mochitest-browser-media"]["state"] == "absent"

    def test_normal_job_rate_disabled_and_run_if(self):
        from reviewstats.testhealth import summarize_tasks
        cfgs = [self._cfg("windows11-64", "win", "mochitest-media"),
                self._cfg("windows11-64", "win", "mochitest-media", "wmfme", tags=["wmfme"], wmfme=True)]
        entries = [self._entry("run.html"),
                   self._entry("skip.html", skip_if=["os == 'win'"]),
                   self._entry("linux_only.html", run_if=["os == 'linux'"]),
                   self._entry("engine.html", run_if=["wmfme"], tags=["wmfme"]),
                   self._entry("var_skip.html", skip_if=["wmfme"], tags=["wmfme"])]
        g = summarize_tasks(entries, cfgs)["groups"]["win"]
        x = g["tasks"]["mochitest-media"]
        # linux_only does not apply; engine runs only in the wmfme job by design.
        assert (x["applicable"], x["normal"], x["disabled"], x["by_design"]) == (3, 2, 1, 1)
        assert x["rate"] == 66.7 and x["skipped_in_variant"] == 1
        wm = next(j for j in x["jobs"] if j["variant"] == "wmfme")
        assert wm["tags"] == ["wmfme"] and (wm["run"], wm["scope"]) == (1, 2)
        nm = next(j for j in x["jobs"] if j["variant"] is None)
        assert (nm["run"], nm["scope"]) == (x["normal"], x["applicable"])
        assert x["disabled_list"] == ["skip.html"] and x["not_here_list"] == ["linux_only.html"]
        assert x["by_design_list"] == [{"test": "engine.html", "variants": ["wmfme"]}]
        assert g["rate"] == 66.7

    def test_tag_limited_job_does_not_make_a_test_not_applicable(self):
        from reviewstats.testhealth import summarize_tasks
        cfgs = [self._cfg("macosx1500-aarch64", "mac", "mochitest-media", "mda-gpu",
                          tags=["media-gpu"], mda_gpu=True)]
        out = summarize_tasks([self._entry("untagged.html"),
                               self._entry("gpu.html", tags=["media-gpu"])], cfgs)
        x = out["groups"]["mac"]["tasks"]["mochitest-media"]
        assert x["applicable"] == 2 and x["not_scheduled"] == 2 and x["jobs"][0]["run"] == 1

    def test_test_def_lines_find_the_manifest_section(self):
        from reviewstats.testhealth import test_def_lines
        entries = [{"test": "dom/media/test/a.html", "manifest": "dom/media/test/mochitest.toml",
                    "section": "a.html"},
                   {"test": "dom/media/test/gone.html", "manifest": "dom/media/test/mochitest.toml",
                    "section": "gone.html"}]
        texts = {"dom/media/test/mochitest.toml": '[DEFAULT]\n\n["a.html"]\nskip-if = ["true"]\n'}
        out = test_def_lines(entries, {"dom/media/test/a.html", "dom/media/test/gone.html"}, texts)
        assert out["dom/media/test/a.html"] == {"path": "dom/media/test/mochitest.toml", "line": 3}
        assert out["dom/media/test/gone.html"] == {"path": "dom/media/test/gone.html", "line": None}

    def test_wpt_entry_uses_metadata(self):
        from reviewstats.testhealth import entry_result, wpt_task_entries
        summary = {"encrypted-media": {"disabled": [["os == 'win'", "bug 1"]],
                                       "_tests": {"a": {"_filename": "a.html"}}}}
        (e,) = wpt_task_entries(summary, {"encrypted-media": ["encrypted-media/a.html"]})
        assert e["task"] == "web-platform-tests-eme"
        assert entry_result(e, {"os": "win"}) == "skip"
        assert entry_result(e, {"os": "linux"}) == "run"

    def test_tasks_point(self):
        from reviewstats.testhealth import tasks_point
        p = tasks_point("2026-12-28", "abc", {"groups": {"linux": {"rate": 26.5, "normal": 1,
                                                                    "applicable": 4, "x": 0}}})
        assert p == {"date": "2026-12-28", "rev": "abc",
                     "groups": {"linux": {"rate": 26.5, "normal": 1, "applicable": 4}}}


def test_task_defs_finds_the_task_key():
    from reviewstats.testhealth import task_defs
    m = "tasks:\n    mochitest-browser-media:\n        x: 1\n    mochitest-media:\n"
    w = "tasks:\n    web-platform-tests-eme-x:\n    web-platform-tests-eme:\n"
    d = task_defs({"taskcluster/kinds/mochitest/kind.yml": m,
                   "taskcluster/kinds/web-platform-tests/kind.yml": w})
    assert d["mochitest-media"]["line"] == 4 and d["mochitest-browser-media"]["line"] == 2
    assert d["web-platform-tests-eme"]["line"] == 3
    assert "web-platform-tests-webcodecs" not in d
