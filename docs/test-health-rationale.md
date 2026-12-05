# Media Health → Tests: why each section is here

The Tests subview answers one question for the media team: **on each platform,
how much of the media test suite really guards the code, and what should we fix
first?** Each section below has to earn its place. For each one this file gives
the question it answers, the evidence that the question matters (numbers
measured on 2026-12-05 at revision `a4485b50f20a`), the action it leads to, the
prior art it borrows from, and its limits.

A section that cannot name an action was left out. The list of what was left
out, and why, is at the end.

---

## 1. Tests that run, per platform

**Question.** On each platform, what share of our tests runs in CI?

**Why it matters.** A disabled test stops guarding the code on that platform.
CI stays green, so nobody sees the loss. The measured shares:

| | Gecko harness | WPT | Line coverage |
|---|---|---|---|
| Linux | 98.3% (19 of 1,099 disabled) | 96.8% (41 of 1,293) | 66.9% |
| Windows | 98.5% (17 of 1,119) | 96.6% (44 of 1,293) | 70.6% |
| macOS | 98.7% (14 of 1,102) | 96.8% (41 of 1,293) | no build |
| Android | **86.8% (138 of 1,045)** | 95.6% (57 of 1,293) | 63.9% |

Desktop platforms are level. Android has 7 to 10 times as many disabled
Gecko-harness tests as any desktop platform. That is the main finding, and the team did not
have it in one place before.

**Action.** Look at Android first. Section 2 shows that the loss is in
reftests, crashtests and plain mochitests.

**Why two shares, not one score.** The first version pooled both suites into one
percentage. The eval showed that WPT (1,293 files) outweighed the Gecko suites
(786 manifest tests), so the larger suite set the ranking. A disabled WPT file
and a disabled mochitest also mean different things. The two shares stay apart.

**How a test is counted.** Each skip-if and run-if condition is evaluated
against every CI configuration that runs the test's suite. The configurations
come from `taskcluster/test_configs/test-platforms.yml`, `test-sets.yml` and
`variants.yml`, and are listed on the page. The states are: running,
skipped in some configurations, run only in a variant, scoped to other
platforms, not scheduled, disabled, and unknown. Only "disabled" is a loss.
"Scoped to other platforms" (a run-if, such as the Android-only HLS tests)
is by design, so it is left out of the total.

**Prior art.** The `test-info` report that `mach test-info` produces, published
daily as `test-info-all-tests.json`. The per-platform "% of expected tests that
ran" in the desktop QA release dashboard (`dte-quality-observability` on Quick).

**Limits.** gtest is not counted, because its skips are in the code
(`DISABLED_`, `GTEST_SKIP`) and not in a manifest. Sanitizer and coverage
builds are left out, so a skip that only hits those builds is not a loss. Media
tests outside `dom/media` (for example `toolkit/content` media tests) are out of
scope.

## 2. Where the disabled tests are

**Question.** Which suite or spec area holds the loss?

**Why it matters.** A platform total does not tell anyone that the problem is
theirs. On Android the split is very uneven: **21 of 25 reftests (84%)**, 50 of
318 crashtests (16%), 67 of 701 mochitests (10%) and 30 of 328 webvtt WPT
files are disabled. Every other row is below 10%.

**Action.** The owner of the row with the most loss starts there. For Android
reftests, most skips cite bug 2024599 (see section 4).

## 3. Disabled tests, by platform

**Question.** Which tests exactly, and why are they off?

**Why it matters.** A count gives no next step. The eval found that the first
version computed this list and did not show it. Of the 208 tests disabled on at
least one platform, 133 cite a bug in the manifest. 75 cite no bug, so nobody
can say why they are off.

**Action.** Pick a row, read the condition and the cited bug, and re-run the
test on try.

## 4. Skips that may have outlived their reason

**Question.** Which skips cite a bug that is already fixed?

**Why it matters.** This is the "disabled and forgotten" case that started this
work. A skip is added while a bug is open, and nothing removes it when the bug
is fixed. Of 316 skip annotations, 126 cite no bug. The median cited bug is 7.7
years old. 25 manifest skips (9 bugs) and 20 WPT disables cite a bug that is
RESOLVED FIXED.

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

**Prior art.** Stockwell's disable workflow, which adds these skips. Bocoup's
`wpt-disabled-tests-report`, which listed disabled WPT tests per engine and
stopped updating in 2020.

**Limits.** A FIXED bug is a lead, not proof: the fix can be partial, and a
manifest can say a skip is on purpose (for example `test_audioDocumentTitle`).

## 5. Intermittent failures

**Question.** Which flaky tests are about to be disabled, and which have we
stopped looking at?

**Why it matters.** Intermittent failures are how tests get disabled. In the
21 days to 2026-12-05, 51 of 207 open media intermittent bugs fired 1,634
times. **4 bugs are over the Stockwell disable bar** (150 failures in 21 days),
so they are the next tests we are likely to lose. 21 bugs have been open more
than a year and still fire.

**Action.** Fix or triage the bugs over the bar before sheriffs disable the
test.

**Why the platform split is folded away.** The counts are raw. A platform with
more CI jobs fails more often for the same flakiness, so ranking platforms by
raw count would mislead (eval finding 10). The split stays available to see
where one bug fires.

**Prior art.** Stockwell's thresholds, the Treeherder Intermittent Failures
view, and the "% marked intermittent" view in `atrain-fenix-unit-job-health`.

**Limits.** Only failures that sheriffs classified count. Media tests whose bugs
are filed outside the media components are missed.

## 6. Code the tests do not reach

**Question.** Which code has no test at all, on which platform?

**Why it matters.** Sections 1 to 5 count tests. They cannot see code that no
test reaches. Line coverage of playback source is 72.7% overall, but the gaps
are large and platform-shaped:

| Area | All | Linux | Windows | Android |
|---|---|---|---|---|
| platforms/omx | 0% | 0% | 0% | 0% |
| hls | 0.7% | n/a | n/a | 0.7% |
| platforms/ffmpeg | 42.3% | **31.2%** | 60.5% | 52.1% |
| eme | 55.1% | 57.5% | 62.2% | **34.0%** |
| platforms/wmf | 45.1% | n/a | 45.1% | n/a |

43 files of 50 or more lines are under 20% coverage. FFmpeg on Linux, the
platform that depends on it most, is the least covered.

**Action.** Add tests where a shipped decoder or CDM path has low coverage on
the platform that ships it.

**Prior art.** The coverage that coverage.moz.tools showed until March 2026, and
that Searchfox shows now. The data comes from the same relman bucket.

**Limits.** There is no macOS coverage build, so `platforms/apple` is never
measured. Runs vary by a few points week to week.

## 7. Media WPT across browsers

**Question.** Where does Firefox fail a spec test that other engines pass?

**Why it matters.** A test that passes in Chrome and Safari but fails in
Firefox points at a Firefox bug, not a test bug. These are the gaps a web
developer meets. Firefox has the lowest pass rate of the three in
media-source (69.9%), mediasession (70.0%), webaudio (89.3%) and webvtt
(96.4%). 67 webaudio tests and 11 media-source tests fail only in Firefox.

**Action.** Each "fail only in Firefox" count links to the wpt.fyi results.

**Prior art.** wpt.fyi's browser-specific-failure (BSF) metric, which the
Interop project uses.

**Limits.** This is the one section that is not per platform: wpt.fyi runs
Firefox and Chrome on Linux and Safari on macOS.

---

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
