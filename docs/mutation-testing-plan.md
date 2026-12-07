# Mutation testing for Firefox media: plan

Line coverage says which code ran. It does not say whether a test would fail
if that code were wrong. Mutation testing answers that: plant a small bug (a
**mutant**) in the real code, run the tests, and see whether any test fails.
A mutant that no test catches **survived**: the code runs, but no test checks it.

Status (2026-12-07): a local pilot of extreme mutation on gtest-covered media
code. Everything else here is for later planning.

## Two kinds of mutant

| Kind | Mutant | What it finds | Cost |
|---|---|---|---|
| Extreme ("pseudo-tested") | The whole function body becomes `return <default>;` | Functions that run in tests but that no test checks | One mutant per function |
| Fine ("sampled mutation") | One operator or value changes: `>=` → `>`, a condition flips, a constant changes | Checks that miss edge cases and boundaries | Many mutants per function, so a random sample per area |

The share of mutants that tests catch is the **mutation score**. A sample of n
mutants gives an error of about ±1.96·√(p(1−p)/n): ±13 points for 50, ±9 for
100, ±6 for 200, at p = 0.3, 95% confidence.

## What others do

- **Google** runs mutation testing at code review: only on changed lines that
  tests cover, skipping "arid" code (logging, trivial code) by rules learned
  from developer feedback, and posting a few survivors as review comments. The
  2018 paper reports 1.1 million mutants and 150,000 useful review findings.
  Petrović and Ivanković, "State of Mutation Testing at Google", ICSE-SEIP 2018;
  Petrović, Ivanković, Fraser and Just, "Practical Mutation Testing at Scale",
  IEEE TSE 2021.
- **Meta** uses an LLM to write mutants for one risk area and tests that catch
  them (ACH). "Mutation-Guided LLM-based Test Generation at Meta", 2025.
- **Chromium** has no public mutation-testing framework. Its testing docs cover
  gtest, browser tests, coverage and fuzzing.

## Tools for C++

- **Mull** (LLVM based, Apache-2.0). Firefox builds with Clang on every
  platform, so it fits. Mull changes the compiled code, and can compile many
  mutants into one binary and turn one on per run, which avoids one rebuild per
  mutant. Not yet tried on libxul.
- **Dextool**. With Mull, the only C++ tool a 2022 Chalmers study found fit for
  CI.
- **Source edits plus incremental build** (the pilot). No new tool; one rebuild
  of one file and a relink of the gtest libxul per mutant.

## Mozilla pieces that help

- **gtest** runs in seconds, so mutants on gtest-covered code are cheap.
- **Per-test coverage**: the `test-coverage` task (`--per-test-coverage`,
  `taskcluster/kinds/test/misc.yml`) records which lines each test reaches. It
  runs only for test files changed in the push.
- **Try**: each mutant can be one try push that runs only the area's tests
  (`./mach try fuzzy <path>`). Parallel, but uses shared CI money.
- **Code-review bot**: already posts static-analysis results on Phabricator; the
  place where Google-style findings would go.
- **Fuzzing** is a different check (it mutates input, not code): libFuzzer
  targets via `FUZZING_INTERFACES`, prebuilt fuzzing builds via `fuzzfetch`.
  Media has 7 demuxer targets in `dom/media/fuzz/FuzzMedia.cpp`.

## Where each part runs

| Part | Where | Why |
|---|---|---|
| Extreme mutation pilot, one area | Local, debug build | Needs a Firefox build; a GitHub runner has about 14 GB disk |
| Sampled mutation score per area, once per release cycle | Local overnight, or try | Same; about 12 h for 50 mochitest mutants, much less with gtest |
| Mull with one build for many mutants | Local first | Unproven on libxul |
| Mutants on changed lines at review | Taskcluster plus the code-review bot | The Google model; needs infra team work |

## Steps

1. **Pilot (now):** extreme mutation on gtest-covered code under
   `dom/media/platforms/agnostic/bytestreams` (H.264 and H.265 parsing).
   Result: the share of covered functions that no gtest checks.
2. **Mochitest area:** the same on one mochitest-covered area, for example
   `dom/media/mediasource`, rerunning every survivor once to rule out
   flakiness.
3. **Mull trial:** build one media gtest target with Mull and compare its
   result and cost with step 1.
4. **Fine mutants:** a sample of 100 operator mutants per area, for a mutation
   score with an error range on the dashboard.
5. **Review-time mutants:** propose to the code-review bot owners: mutants on
   the changed, covered lines of dom/media patches, survivors posted on
   Phabricator.

## Limits

- A survivor can be an **equivalent mutant**: the change does not alter
  behaviour, so no test could catch it. Each survivor needs a quick look.
- A flaky test can fail by chance and "catch" a mutant. Survivors are rerun;
  catches by a known intermittent test are rerun too.
- The local machine only builds macOS code, so Windows (WMF) and Android paths
  need a Windows machine or try.
