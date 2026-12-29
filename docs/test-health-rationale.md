# Media Health → Tests: why each section is here

The Tests subview answers one question for the media team: **on each platform,
how much of the media test suite really guards the code, and what should we fix
first?** Each section below has to earn its place. For each one this file gives
the question it answers, the evidence that the question matters (numbers
measured on 2026-12-05 at revision `a4485b50f20a`, task graph
`2760c7e8a7f5`), the action it leads to, the
prior art it borrows from, and its limits.

A section that cannot name an action was left out. The list of what was left
out, and why, is at the end.

**What the first version of the page shows.** After the team lead's review on
2026-12-07, the page keeps sections 1, 2, 8 and 9, with short text and a weekly
trend for section 1. Sections 3 to 7 are kept below as a record of what was
measured and found. The fetcher still computes them, so they can come back. The
review said they did not help enough yet.

---

## 1. Tests that run, per platform

**Question.** On each platform, what share of our tests runs in CI?

**Why it matters.** A disabled test stops guarding the code on that platform.
CI stays green, so nobody sees the loss. The measured shares:

| | Gecko harness | of which in a default config | WPT | Line coverage |
|---|---|---|---|---|
| Linux | 99.1% (10 of 1,067 disabled) | **35.1%** | 96.8% (41 of 1,293) | 66.9% |
| Windows | 98.9% (12 of 1,092) | 96.8% | 96.6% (44 of 1,293) | 70.6% |
| macOS | 98.5% (16 of 1,074) | 97.7% | 96.8% (41 of 1,293) | no build |
| Android | **85.9% (143 of 1,017)** | 85.5% | 95.6% (57 of 1,293) | 63.9% |

Desktop platforms are level. Android has 9 to 14 times as many disabled
Gecko-harness tests as any desktop platform. That is the main finding, and the
team did not have it in one place before. The second finding is on Linux: 683
of its 1,067 Gecko-harness tests run only in a variant, so only 35.1% run in a
default configuration (section 3).

**Trend.** Each card's Gecko-harness share has a weekly trend over the last
year. Each point reruns today's rules on that week's `test-info-all` artifact
(Taskcluster index `gecko.v2.mozilla-central.pushdate.<date>`) and that
revision's task graph. Artifacts expire after about a year. Revisions before
the move to git are mapped with Lando's `hg2git` API. There is no dated WPT
metadata summary, so WPT has no trend.

**What the trend shows (2025-12-08 to 2026-11-30, 52 weeks).** Desktop is
flat. On Android, disabled Gecko-harness tests rose from 117 to 143 over the
year, without a week of recovery: tests are disabled and not re-enabled. Android's
default-config share jumped from 62% to 86% on 2026-10-05, which is a CI
schedule change, not a test change.

**Why a second share.** The third eval showed that counting a variant-only
test as running made Linux look level with the other platforms, which hid the
largest CI gap. Each card now also gives the share that runs in a default
configuration, and names the machines when the default run is limited to some
of them (macOS: only Intel 10.15).

**Action.** Look at Android first. Section 2 shows that the loss is in
reftests, crashtests and plain mochitests.

**Why two shares, not one score.** The first version pooled both suites into one
percentage. The eval showed that WPT (1,293 files) outweighed the Gecko suites
(786 manifest tests), so the larger suite set the ranking. A disabled WPT file
and a disabled mochitest also mean different things. The two shares stay apart.

**How a test is counted.** Each skip-if and run-if condition is evaluated
against every CI configuration that runs the test's suite. The configurations
come from `target-tasks.json` of the latest mozilla-central decision task (311
configurations after sanitizer and coverage builds are dropped), with variant
flags from `taskcluster/test_configs/variants.yml`. The first two versions used
a hand-written list, which the second eval showed was wrong for Linux. A
manifest's `subsuite` picks the suite (`subsuite = "media"` runs in
`mochitest-media`, not `mochitest-plain`), and a variant that runs only tagged
tests (`wmfme`: `media-engine-compatible`, `mda-gpu`: `media-gpu`) counts only
for tests with that tag. The states are: running,
skipped in some configurations, run only in a variant, scoped to other
platforms, not scheduled, disabled, and unknown. Only "disabled" is a loss.
"Scoped to other platforms" (a run-if, such as the Android-only HLS tests)
is by design, so it is left out of the total.

**Prior art.** Taskcluster also publishes `test-info-disabled-by-os`
(`test-info-disabled-on-<os>.json`). It matches platform words in skip
conditions as text, so it counts `skip-if = os != 'android'` as disabled on
Android. This page evaluates the conditions instead. The `test-info` report that `mach test-info` produces, published
daily as `test-info-all-tests.json`. The per-platform "% of expected tests that
ran" in the desktop QA release dashboard (`dte-quality-observability` on Quick).

**Limits.** gtest is not counted, because its skips are in the code
(`DISABLED_`, `GTEST_SKIP`) and not in a manifest. Sanitizer and coverage
builds are left out, so a skip that only hits those builds is not a loss. Media
tests outside `dom/media` (for example `toolkit/content` media tests) are out of
scope, and so are WebRTC and capture (`dom/media/webrtc`,
`dom/media/systemservices`, `dom/media/tests`). The task graph and the test list
come from two nightly tasks, so their revisions differ by up to a day.

## 2. Where the disabled tests are (not on the page in v1)

**Question.** Which suite or spec area holds the loss?

**Why it matters.** A platform total does not tell anyone that the problem is
theirs. On Android the split is very uneven: **34 of 42 reftests (81%)**, 43 of
274 crashtests (16%), 66 of 700 mochitests (9%) and 30 of 328 webvtt WPT
files are disabled. Every other row is below 10%.

**Action.** The owner of the row with the most loss starts there. Section 4
shows that most of the Android rows come from a few blanket skips.

**What the second eval changed.** The first reftest parser read
`fuzzy(0-1,0-10)` as the test type and dropped the line, so it counted 25
reftests, not 42. It also counted `skip-if(!winWidget)` (the way a reftest list
says "Windows only", since the lists have no run-if) as a loss on every other
platform. Such a skip is now scoping, as run-if is in a TOML manifest.

**What the third eval changed.** The same rule now applies to TOML manifests
(`skip-if = os != 'android'` is "Android only"), and run-if is read before
skip-if. Before, `test_hw_video_decoding.html` (`skip-if = !mda_gpu`,
`run-if = os == 'win'`) and the HEVC tests read as disabled on Linux, the
tests the team would chase first. Linux went from 15 disabled to 10.

## 3. What CI runs for media, per platform (not on the page in v1)

**Question.** When a test "runs" on a platform, in which configuration?

**Why it matters.** A test counts as running if any CI job runs it. The default
job (Fission on, hardware WebRender) is closest to what users ship; a variant
changes one thing. The task graph shows two gaps that no skip-if shows:

- **Linux has no default `mochitest-media` run.** It runs only as `nofis`,
  `swr`, `swr+nofis`, `repeat` and `standalone`. The default rule of the
  `mochitest-media` entry in `taskcluster/kinds/mochitest/kind.yml` ends with
  `(?!.*-qr).*: []`, and Linux test platforms no longer carry `-qr`, so the
  default run is filtered out. The same entry limits `no-fission` and
  `webrender-sw+no-fission` on Linux to mozilla-central. This is why 683 Linux
  tests are "run only in a variant".
- **Apple Silicon has no default `mochitest-media` run.** The same rule removes
  it from `macosx1500-aarch64`, which has no `-qr` either. The default run is
  only on `macosx1015-64-qr` (Intel, macOS 10.15). On Apple Silicon only the
  `mda-gpu` variant runs, and it runs only tests tagged `media-gpu`. So most
  media mochitests never run on the Mac hardware most users have, and a test
  skipped on macOS 10.15 runs nowhere by default on macOS.
- **Linux has no `mda-gpu` run.** The `media-gpu` variant has entries for
  Windows hw-ref, macOS and Android hardware only, so Linux hardware decoding
  has no CI test.

**Action.** Ask whether the Linux and Apple Silicon default runs were dropped on
purpose. If not, it is a one-line fix in the kind file.

**Limits.** This is mozilla-central's graph. Autoland and try schedule less.

## 4. Same condition, many tests (not on the page in v1)

**Question.** Which conditions, copied onto many tests of one manifest, turn
off the most tests?

**Why it matters.** 8 groups disable 102 tests between them, most of the
Android loss. Each test has its own annotation, so the edit touches every line,
but each group is one try push to check. The largest is `skip-if(Android)` on 30 of the 31 WebCodecs crashtests, with no bug
cited. WebCodecs is enabled on Android in Nightly
(`dom.media.webcodecs.enabled` is `@IS_NIGHTLY_BUILD@` there), so CI runs the
feature but none of its crash regressions are checked on Android.

**Action.** Re-run the group on try without the condition and keep the tests
that pass.

**What the third eval changed.** The first version called these "blanket
skips" and "one edit to undo", which was false: they are per-test lines. It
also grouped WPT files with no shared condition (webvtt: 25 files, 4 unrelated
bugs) into one row. WPT files are now left out of this table.

## 5. Disabled tests, by platform (not on the page in v1)

**Question.** Which tests exactly, and why are they off?

**Why it matters.** A count gives no next step. The eval found that the first
version computed this list and did not show it. Of the 211 tests disabled on at
least one platform, 138 cite a bug in the manifest. 73 cite no bug, so nobody
can say why they are off.

**Action.** Pick a row, read the condition and the cited bug, and re-run the
test on try.

## 6. Skips that may have outlived their reason (not on the page in v1)

**Question.** Which skips cite a bug that is already fixed?

**Why it matters.** This is the "disabled and forgotten" case that started this
work. A skip is added while a bug is open, and nothing removes it when the bug
is fixed. Of 308 skip annotations, 124 cite no bug. The median cited bug is 7.7
years old. After the rules below, only 1 skip is a strong lead (bug 475110, and
its manifest comment says the skip is on purpose). 63 skips on 17 bugs are weak
leads. The honest finding is that a closed bug is almost never a reason to
re-enable a media test: the bug was closed by the skip.

**Why only skips.** `fail-if` and `fails-if` tests still run. When their bug is
fixed, CI reports an unexpected pass, so they cannot go stale silently. A skip
can.

**Why a "weaker leads" group.** The eval found that many "fixed" bugs were the
disabling itself ("Disable EME persistent… WPT") or a platform set-up ("Run
mochitest-browser-chrome on macosx1500…"). Such a bug is FIXED because the skip
landed, not because the cause went away. 24 skips match that pattern and are
shown apart. The first version also took the bug from the wrong WPT metadata
entry, which made about two thirds of the WPT list false. The bug now comes
from the entry that matched.

The second eval found two more false leads. A reftest line has one trailing
comment for all its annotations, so on a line with `fuzzy-if(…) skip-if(…)` the
bug may be about the fuzz, not the skip (bug 2024599 is such a case). And a
skip citing one fixed and one open bug still waits on the open one. Ambiguous
lines are now weak leads, each with its reason on the page, and a lead needs
every cited bug closed.

The third eval found that 23 of the 25 remaining strong leads were also false:
the bug was closed by the disabling patch. A FIXED bug is now a weak lead when
its whiteboard has `[stockwell disabled]`, when a landing comment on it
(pulsebot or Lando) disables or skips a test, or when its summary says it is an
intermittent failure. The age uses `cf_last_resolved`, not the last change.

**Dormant open bugs.** The eval also found the opposite case: a skip whose
cited bugs are all open but dead. Bug 1232305, an Autophone tracking bug
untouched since 2019, is cited by 12 skips. The page lists skips whose every
cited bug has been idle for 5 years (14 skips, 3 bugs).

**Prior art.** Stockwell's disable workflow, which adds these skips. Bocoup's
`wpt-disabled-tests-report`, which listed disabled WPT tests per engine and
stopped updating in 2020.

**Limits.** A FIXED bug is a lead, not proof: the fix can be partial, and a
manifest can say a skip is on purpose (for example `test_audioDocumentTitle`).

## 7. Intermittent failures (not on the page in v1)

**Question.** Which flaky tests are about to be disabled, and which have we
stopped looking at?

**Why it matters.** Intermittent failures are how tests get disabled. In the
21 days to 2026-12-05, 51 of 207 open media intermittent bugs fired 1,634
times. **4 bugs are over the Stockwell disable bar** (150 failures in 21 days),
so they are the next tests we are likely to lose. 21 bugs have been open more
than a year and still fire.

**Why the bar is split.** Of the 4 bugs over the bar, 2 are about one test
(bug 1775552, bug 2091791) and 2 are an assertion or sanitizer failure across
many tests (bug 2055042, bug 1986118). Sheriffs disable a test for the first
kind. Disabling one test does not stop the second kind, so it needs a code fix.
The first version showed them as one list of "tests about to be lost", which
was wrong for half of them.

**Action.** Fix or triage the single-test bugs before sheriffs disable the
test. Give the crash bugs to the owner of the asserting code.

**Why the platform split is folded away.** The counts are raw. A platform with
more CI jobs fails more often for the same flakiness, so ranking platforms by
raw count would mislead (eval finding 10). The split stays available to see
where one bug fires.

**Prior art.** Stockwell's thresholds, the Treeherder Intermittent Failures
view, and the "% marked intermittent" view in `atrain-fenix-unit-job-health`.

**Limits.** Only failures that sheriffs classified count. Media tests whose bugs
are filed outside the media components are missed.

## 8. Code the tests do not reach (not on the page in v1)

**Question.** Which code has no test at all, on which platform?

**Why it matters.** Sections 1 to 7 count tests. They cannot see code that no
test reaches. Line coverage of playback source is 72.7% overall, but the gaps
are large and platform-shaped:

| Area | All | Linux | Windows | Android |
|---|---|---|---|---|
| hls | 0.7% | n/a | n/a | 0.7% |
| platforms/ffmpeg | 42.3% | **31.2%** | 60.5% | 52.1% |
| eme | 55.1% | 57.5% | 62.2% | **34.0%** |
| platforms/wmf | 45.1% | n/a | 45.1% | n/a |

43 files of 50 or more lines are under 20% coverage.

**Read with the coverage schedule.** Low coverage has three causes. The third
eval showed that the first version blamed all of it on missing tests:

1. **The coverage build does not run the suite.** The `mochitest-media` entry
   in `taskcluster/kinds/mochitest/kind.yml` has `linux.*-ccov/opt: []`, so the
   Linux coverage build runs no media mochitests. FFmpeg on Linux at 31.2% and
   imagecapture on Linux at 0% (Windows 75.3%) come from that, not from missing
   tests. The page lists the media suites each coverage build runs.
2. **The code runs in a process whose coverage may not be collected.** The
   Media Foundation engine files (`MFMediaEngineParent.cpp`,
   `MFCDMSession.cpp`) read 0% on Windows although the Windows coverage build
   runs the `wmfme` variant.
3. **No test exists.**

**Action.** For cause 1, schedule `mochitest-media` on the Linux coverage build.
For cause 2, check that the utility and RDD processes write coverage. Only
cause 3 needs new tests.

**Prior art.** The coverage that coverage.moz.tools showed until March 2026, and
that Searchfox shows now. The data comes from the same relman bucket.

**Limits.** There is no macOS coverage build, so `platforms/apple` is never
measured. Runs vary by a few points week to week. `platforms/omx` shows 0% on
every build. That most likely means no coverage build compiles it, so it is
listed apart and not ranked as the worst-tested area.

## 9. Media WPT across browsers

**Question.** Where does Firefox fail a spec test that other engines pass?

**Why it matters.** A test that passes in Chrome and Safari but fails in
Firefox points at a Firefox bug, not a test bug. These are the gaps a web
developer meets. Firefox has the lowest pass rate of the three in
media-source (69.9%), webcodecs (74.7%), webaudio (89.3%) and webvtt (96.4%).
mediasession (70.0%) is lowest too, but over only 9 tests. 67 webaudio tests and 11 media-source tests fail only in Firefox.

**Which directories.** The first versions used a hand-picked list of 9
directories. The page now takes every WPT directory that
`testing/web-platform/moz.build` files under a media component (Audio/Video:
Playback, Web Codecs, Recording, and Web Audio), plus `media-capabilities`
(filed under WebRTC: Audio/Video) and HTML's `media-elements` (filed under DOM).
This adds `media-playback-quality`, `remote-playback`, `video-rvfc`,
`mediacapture-record`, `mediacapture-fromelement`, `mediacapture-image` and
`media`. WebRTC and capture directories (`mediacapture-streams`,
`screen-capture`) stay out, as in section 1.

**Action.** Each Firefox-only failure needs a bug or a known reason; the page
lists them per directory. A pass rate over fewer than 20 tests (mediasession, 9
tests) is not ranked.

**Why it stays, though weaker.** The third eval rated this the weakest section,
because it is not per platform. It stays for one reason: no other section sees a
test that runs and fails. A disabled test is visible in sections 1 to 6; a test
that runs and is expected to fail is not.

**Prior art.** wpt.fyi's browser-specific-failure (BSF) metric, which the
Interop project uses.

**Limits.** This is the one section that is not per platform: wpt.fyi runs
Firefox and Chrome on Linux and Safari on macOS.

---

## 10. How strong the tests are (not on the page in v1)

Coverage says a line ran. It does not say a test would fail if the line were
wrong. This section asks that question four ways. The plan for the parts that
need a Firefox build is `docs/mutation-testing-plan.md`.

**Run, never checked.** A line that only crash tests (`crashtest`,
`web-platform-tests-crashtest`) run is reached, but no test checks its result:
a crash test fails only when Firefox crashes. Source: the per-suite files
`all:<suite>.json.zstd` in the relman coverage bucket, the same upload as
section 8. `build` and `source-test` coverage also count as not checked: it is
code run while packaging. 2026-12-07: 922 of 103,687 covered playback lines
(0.9%). Highest by area: platforms/wrappers 4.3%, flac 3.5%, mp4 3.1%.

The bucket has no file for `web-platform-tests-webcodecs` or
`web-platform-tests-eme`, though CI runs both. So the WPT checks of WebCodecs and
EME are invisible: before this was handled, webcodecs read as 37.7% "never
checked" (1,908 lines, `DecoderTemplate.cpp` 465 of 465), only because crash
tests were the one suite with a file. Such areas (`AREA_SUITES`) show "no
data" and are left out of the totals.

**One suite only.** A line one suite alone runs loses all coverage if that
suite stops running or its test is skipped. 16,736 lines (16.1%); by suite,
web-platform-tests 4,970, mochitest-media 4,609, gtest 4,210,
mochitest-browser-chrome 1,230, crashtest 913. Pitfall: the bucket has no macOS and the Linux coverage build runs no
mochitest-media, so "one suite" is per coverage build, not per platform.

**Regressions past CI.** Bugzilla bugs in the media components with
`regressed_by` set, filed in the last 365 days. A regression that CI found
(keywords `intermittent-failure`, `perf-alert`, or an "Intermittent"/"Perma"
summary, or a WPT expectation change) was caught. A build break (a "fails to
build" or compiler-error summary) is left out: the build is the check, there
is no test to escape. Every other one got past the tests. Where it was found:
fuzzing and sanitizers (`[bugmon:` whiteboard, `fuzzblocker`, the `bugmon`
account, or a summary in sanitizer or assertion format), crash reports (a
crash signature), or a person. 2026-12-07: 140 of 191 fixed or open got past
CI (people 74, fuzzing and sanitizers 37, crash reports 29); 10 build breaks
left out. The first version counted 106 as "people": an eval found 21
fuzzing bugs without a bugmon tag, 8 build breaks and 2 CI finds among them. Pitfall: `regressed_by` is set unevenly, and
security bugs are hidden from anonymous REST, so this undercounts.

**Fix added a test.** For each fixed escape, the GitHub commits that pulsebot
posted on the bug, and the files they changed (GitHub commit API, cached in
`.commit_files_cache`). A fix that changed a file under a test directory,
`testing/web-platform/` (not its `meta/` expectation files) or a `test_*` file
added or changed a test. A new crash test counts. 48 of 110 (43.6%); 5 had no
landing comment. The `in-testsuite` flag was the first
choice, but only 21 of 126 fixed escapes have it set (2026-12-07). Pitfall: a security fix
often lands its test later in another bug, so "no test" overcounts.

**Fuzz targets.** The known libFuzzer targets (a fixed file list,
`FUZZ_FILES`), read at the
artifact revision: 7 demuxers in `dom/media/fuzz/FuzzMedia.cpp`, the SDP and
STUN parsers, dav1d and libaom. Mozilla's DOM fuzzers also reach media; their
coverage is not public, so the page lists targets and fuzz-found regressions,
not a fuzz coverage number.

**Emptied, no test failed (local pilot).** Extreme mutation (Niedermayr et
al., "Will my tests tell me if I break this code?", CSD 2016; Vera-Pérez et
al., Descartes, EMSE 2018): replace each function body with `return <default>`
and run the gtests. A function that gtest reaches but whose emptied version no
gtest catches is "pseudo-tested". Run with `tools/mutation_pilot.py` in a
local debug build, summarized by `tools/mutation_summary.py` into
`playback/data_mutation.json`. Reach comes from the `all:gtest` coverage at the
coverage revision; a function with unknown reach is left out of the share.
Mutants per return type: void empties the body, bool returns `false` and
`true`, `Result<T, E>` returns `Err(NS_ERROR_FAILURE)` and `Ok`/`T{}`, others
return `{}`. A mutant that does not build is "invalid" and shown as a count.
A survivor runs twice, so a flaky pass is not a survivor. The baseline run
must pass first. All functions in the four files are run, not a sample, so no
error range is shown. It runs locally because each mutant needs a libxul
rebuild (about 35 s with an incremental debug build).

First result, 2026-12-07, tree 590340cc7617, 12 gtest suites (the two 4K
realtime encoder tests are left out: they fail on the local machine without
any mutant). 169 mutants over 113 functions in
`dom/media/platforms/agnostic/bytestreams` took 151 minutes. 4 mutants did not
build, none was flaky. Of 88 functions that gtest reaches: 55 caught every
mutant, 13 caught some, and 20 (22.7%) caught none. 23 more functions gtest
never runs. The 20 include the colour-space mapping (`GetPrimaryID`,
`GetTransferID`, `GetMatrixID`, `SPSData::ColorSpace`, `SPSData::ColorDepth`,
in both H264.cpp and H265.cpp), `H264::ComputeMaxRefFrames`,
`H264::HasSPS`, the H.265 DPB limits (`GetMaxLumaPs`, `GetDpbMaxPicBuf`) and
`AnnexB::ConvertSampleToAVCC`. Mochitests may still catch some of them; this
pilot runs only gtest.

## Proposed next signals (research, 2026-12-07)

Line coverage alone says which lines ran, not whether a test checked them, and
not whether the code matters. Research on test quality since 2018 points to
signals that add to it. Each one below has a public Mozilla source that was
checked on 2026-12-07, and fits the weekly GitHub Action.

| Signal | Question | Evidence | Source | Main pitfall |
|---|---|---|---|---|
| Patch coverage | Do new media patches come with tests that run the new lines? | Ivanković et al., "Code Coverage at Google", ESEC/FSE 2019: coverage helps per change, not as a project total | `commit_coverage.json.zst` in the relman bucket (hg changeset → added, covered lines), media commits from the GitHub API, hashes mapped with Lando `git2hg` | No per-platform split; line coverage only |
| Escaped regressions vs. backouts | Do our tests catch regressions before landing, or do users find them? | Defect detection effectiveness; DORA change-failure rate | Bugzilla `regressed_by` on Audio/Video bugs (206 of 1,184 fixed in a year); `Revert "Bug N …"` commits under dom/media (26 of 388 in Nov 2026) | `regressed_by` is set unevenly; security bugs are hidden from anonymous REST |
| Crashes per platform (trend) | Is a platform's shipped media code getting less stable? | Rahman and Rigby, ESEC/FSE 2018 use Firefox crash reports as the outcome of test quality | crash-stats SuperSearch, media signatures, facet by platform and process (RDD) | Volume follows user count; compare a platform with itself over time, not platforms with each other |
| Hotspots | Which files change often, are complex and are not covered? | Tornhill and Borg, "Code Red", TechDebt 2022; Nagappan and Ball, ICSE 2005 (churn predicts defects) | GitHub commit history (churn), the coverage bucket, `lizard` or `rust-code-analysis` on a sparse checkout | A risk ranking, not a score |
| Fuzzing inventory and fuzz-found bugs | Which media inputs are fuzzed, and what do fuzzers find? | Böhme et al., ICSE 2022: fuzz coverage and bugs found do not rank the same | `dom/media/fuzz/FuzzMedia.cpp` (7 demuxer targets: ADTS, FLAC, MP3, MP4, Ogg, WAV, WebM); Bugzilla `[bugmon:` / fuzzing-team reporters (74 and 98 bugs in a year) | No in-tree fuzz target for MSE, WebCodecs, EME, platform decoders or Web Audio; Firefox fuzz coverage is not public |
| Sanitizer matrix | Which media suites run under ASan and TSan, per platform? | Song et al., "SoK: Sanitizing for Security", S&P 2019 | The task graph the page already reads | Says what runs, not what it finds |

Left out after research: **mutation score**, which has the strongest evidence
(Petrović et al., ICSE 2021 and IEEE TSE 2021) but needs libxul builds that do
not fit a GitHub runner; **branch coverage**, which the bucket does not hold;
**CRAP**, which has no empirical validation; **Firefox fuzz coverage**, which is
not public.

The same research confirmed two coverage caveats the page now states: the
bucket has no macOS platform, and the Linux coverage build runs no
`mochitest-media`.

## Considered and left out

| Idea | Why it is not on the page |
|---|---|
| % of patches that also change a test | Measured at 30.2% per patch and 55.0% per bug over 1,661 patches. It needs file lists for every commit (about 1,100 extra GitHub calls), and tree-wide refactors skew it. It is worth adding as a bug-level trend, not as a weekly number. |
| "No gtest references this file" | Too noisy. Well-covered core classes (MediaCache at 92%, MediaDecoder at 88%) have no gtest, because mochitests and WPT cover them. Coverage gives the same signal better. |
| Failure rate per run, per platform | Needs the tests.firefox.dev daily file (about 157 MB a day). It would replace the raw intermittent counts with a real rate, so it is the best next step for section 5. |
| Regressions caught per platform (`ci-value` on Quick) | It shows which configurations catch real backouts, which says whether a platform's tests earn their cost. Its data is only inline in the page, with no API. |
| Escaped bugs per release (`dte-quality-observability`, `mte-mobile-feature-health`) | Shows whether tests miss what users then report. It needs a curated list of regressions, which we do not have yet. |
| Weight by real playback share per OS (`agevisser-drm-widevine-playback`) | It would rank a gap by how many users meet it. It needs telemetry access in the refresh job. |

## What the eval changed

An independent eval of the first version found three blockers, and all of them
were real:

1. A directory's `disabled` did not reach WPT files without their own metadata.
   The EME variants (`vmpSigned`, `playready`) were not modeled, so EME showed
   82 of 100 tests disabled on Windows and macOS. They run in the `eme-signed`
   and `eme-wmf` variants.
2. Tests that run only in a variant (`run-if = wmfme`, `skip-if = !mda_gpu`)
   counted as disabled. Hardware decoding and MFCDM tests are what the team
   cares most about, and the page said they ran nowhere.
3. WPT re-enable candidates took their bug from the wrong metadata entry.

Fixing them changed the headline from "Windows is worst" to "Android is
worst". A later warning also showed that `webrtc` was not modeled, so 59
`skip-if = !webrtc` tests counted as disabled everywhere. The fetcher now
prints every condition identifier that the configuration model does not
define.

A second independent eval checked the fixed version and found these, all real:

1. The hand-written CI configuration list missed that Linux has no default
   `mochitest-media` run and no `mda-gpu` run. Configurations now come from the
   task graph (section 3).
2. `fuzzy(…)` annotations hid reftests (the count went from 25 to 42), and negated skip-ifs counted
   scoping as loss (section 2).
3. Reftest bug citations are ambiguous on lines with several annotations, and a
   skip with an open bug is not stale (section 6).
4. Crash and assertion bugs over the Stockwell bar are not "tests about to be
   lost" (section 7).
5. `platforms/omx` at 0% everywhere is not built, not untested (section 8).
6. `dom/media/tests` is WebRTC test code and was wrongly in scope.
7. A few blanket skips explain most of the Android loss, and a per-test list
   hid that (section 4).

A third independent eval checked that version. Its findings, all real:

1. 23 of 25 strong stale leads were closed by the skip itself (section 6).
2. Coverage was read as "no test" where the coverage build does not run the
   suite or may not collect the process (section 8).
3. run-if was read after skip-if, and `os != …` skip-ifs in TOML counted as
   loss (section 2).
4. "Blanket skips" were per-test lines, and WPT rows had no shared condition
   (section 4).
5. The share hid the Linux variant-only gap (section 1).
6. Dormant open tracking bugs were never leads (section 6).
7. The WPT `openh264` run-info was not modeled, and WPT identifiers were not
   checked. `version` is still unmodeled, and the page says so.

Left as known limits: a WPT test disabled as "not implemented" counts as a
loss, and a WPT file's cited bugs are merged across platforms.
