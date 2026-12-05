"""Test health per platform — the Tests subview of Media Health.

Answers: **on each platform, how much of the media test suite really guards
the code, and what should the team fix first?** The reasons behind each
section, with the evidence, are in docs/test-health-rationale.md.

Four decisions shape it.

**Conditions are evaluated against a model of CI, not against a platform
name.** CI_CONFIGS lists what taskcluster runs for media: each configuration,
its builds, its suites and its variants (wmfme, mda_gpu, the EME variants).
A test is disabled on a platform only when a skip keeps it from running in
every configuration there. A test that only a variant runs, or that a run-if
scopes to another platform, is a different state and not a loss.

**Gecko-harness tests and WPT are two shares, never pooled.** They differ in
size and in what "disabled" means; pooled, the larger suite set the ranking.

**Conditions are parsed, never `eval`ed.** Manifest, wptrunner and reftest
conditions share a small grammar. An unknown identifier is false, as in
manifestparser; the fetcher reports every one, because a flag CI sets and
this model lacks silently reads as false (`webrtc` once did).

**A skip is a re-enable lead when its cited bug is RESOLVED FIXED**, unless
the bug was the disabling or a platform set-up itself. fail-if is not a
skip: the test runs, and CI reports the unexpected pass.
"""

import re
import statistics
from datetime import datetime

PLATFORMS = ("linux", "win", "mac", "android")
PLATFORM_LABELS = {"linux": "Linux", "win": "Windows", "mac": "macOS",
                   "android": "Android"}

_EXCLUDED = ("dom/media/webrtc/", "dom/media/systemservices/")

# Media WPT directories owned by the playback team (dom/media/webaudio and
# dom/media/webvtt are in scope, so their WPT directories are too).
WPT_DIRS = (
    "media-source", "webcodecs", "encrypted-media", "media-capabilities",
    "html/semantics/embedded-content/media-elements", "mediasession",
    "webaudio", "webvtt", "audio-output",
)


def in_playback_scope(path: str) -> bool:
    return path.startswith("dom/media/") and not path.startswith(_EXCLUDED)


# ---------------------------------------------------------------- conditions

_TOKEN = re.compile(r"""
    \s*(?:
      (?P<retest>/((?:\\/|[^/])+)/\.test\(\s*([A-Za-z_]\w*)\s*\))
    | (?P<str>'[^']*'|"[^"]*")
    | (?P<op>==|!=|<=|>=|&&|\|\||[<>!()])
    | (?P<num>\d+(?:\.\d+)*)
    | (?P<ident>[A-Za-z_][A-Za-z0-9_\-]*)
    )""", re.X)

_WORDS = {"and": "&&", "or": "||", "not": "!"}
_CONSTS = {"true": True, "True": True, "false": False, "False": False,
           "None": None, "null": None}


def _tokenize(expr: str) -> list[tuple[str, object]]:
    out, pos, expr = [], 0, expr.strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m or m.end() == pos:
            raise ValueError(f"bad token in {expr!r} at {pos}")
        pos = m.end()
        if m.group("retest"):
            # reftest.list conditions are JS: /pattern/.test(name).
            out.append(("re", (m.group(2), m.group(3))))
        elif m.group("str") is not None:
            out.append(("lit", m.group("str")[1:-1]))
        elif m.group("op"):
            out.append(("op", m.group("op")))
        elif m.group("num"):
            n = m.group("num")
            out.append(("lit", int(n) if n.isdigit() else n))
        else:
            w = m.group("ident")
            if w in _WORDS:
                out.append(("op", _WORDS[w]))
            elif w in _CONSTS:
                out.append(("lit", _CONSTS[w]))
            else:
                out.append(("id", w))
    return out


class _Parser:
    def __init__(self, tokens, env):
        self.t, self.i, self.env = tokens, 0, env

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        if tok[0] is None:
            raise ValueError("unexpected end of condition")
        self.i += 1
        return tok

    def parse(self):
        v = self.or_()
        if self.i != len(self.t):
            raise ValueError(f"trailing tokens: {self.t[self.i:]}")
        return v

    def or_(self):
        v = self.and_()
        while self.peek() == ("op", "||"):
            self.take()
            rhs = self.and_()
            v = bool(v) or bool(rhs)
        return v

    def and_(self):
        v = self.not_()
        while self.peek() == ("op", "&&"):
            self.take()
            rhs = self.not_()
            v = bool(v) and bool(rhs)
        return v

    def not_(self):
        if self.peek() == ("op", "!"):
            self.take()
            return not self.not_()
        return self.cmp()

    def cmp(self):
        lhs = self.atom()
        kind, op = self.peek()
        if kind == "op" and op in ("==", "!=", "<", ">", "<=", ">="):
            self.take()
            rhs = self.atom()
            if op == "==":
                return lhs == rhs
            if op == "!=":
                return lhs != rhs
            try:
                return {"<": lhs < rhs, ">": lhs > rhs,
                        "<=": lhs <= rhs, ">=": lhs >= rhs}[op]
            except TypeError:
                return False
        return lhs

    def atom(self):
        kind, v = self.take()
        if kind == "lit":
            return v
        if kind == "id":
            return self.env.get(v)
        if kind == "re":
            pattern, name = v
            value = self.env.get(name)
            return value is not None and re.search(pattern, str(value)) is not None
        if v == "(":
            inner = self.or_()
            if self.take() != ("op", ")"):
                raise ValueError("missing )")
            return inner
        raise ValueError(f"unexpected {v!r}")


def eval_condition(expr: str, env: dict) -> bool:
    """Evaluate one manifestparser / wptrunner condition against `env`.

    Raises ValueError on anything outside the condition grammar.
    """
    return bool(_Parser(_tokenize(expr), env).parse())


# ---------------------------------------------------------------- CI configs

_BASE_ENV = dict(verify=False, wmfme=False, mda_gpu=False, xorigin=False,
                 standalone=False, crashreporter=True, macos_vm=False,
                 macosVm=False, appname="firefox", is_emulator=False,
                 fission=True, headless=False, ccov=False, asan=False,
                 tsan=False, swgl=False, bits=64, vmpSigned=False,
                 playready=False, emewmf=False, emesigned=False,
                 webrtc=True, repeat=False, **{"verify-standalone": False})

# Suites, as taskcluster names them.
_DESKTOP = frozenset({"mochitest-media", "mochitest-plain", "mochitest-browser-chrome",
                      "mochitest-browser-media", "mochitest-chrome", "xpcshell",
                      "reftest", "crashtest", "web-platform-tests"})

# What CI runs for media, read from taskcluster/test_configs/test-platforms.yml,
# test-sets.yml and variants.yml (main, 2026-12-04). Sanitizer, ccov and
# nightlyasrelease builds are left out: a skip that only hits those is partial
# coverage, not a lost test. Each variant entry is (mozinfo flags, suites).
CI_CONFIGS = (
    {"name": "linux2404-64", "platform": "linux", "builds": ("opt", "debug"),
     "env": dict(os="linux", os_version="24.04", arch="x86_64", processor="x86_64",
                 display="x11"),
     "suites": _DESKTOP, "variants": ()},
    {"name": "linux2204-64-wayland", "platform": "linux", "builds": ("opt", "debug"),
     "env": dict(os="linux", os_version="22.04", arch="x86_64", processor="x86_64",
                 display="wayland"),
     "suites": _DESKTOP, "variants": ()},
    {"name": "windows11-64-25h2", "platform": "win", "builds": ("opt", "debug"),
     "env": dict(os="win", os_version="11.26200", arch="x86_64", processor="x86_64"),
     "suites": _DESKTOP - {"reftest", "crashtest"},
     "variants": (({"wmfme": True}, {"mochitest-media", "mochitest-browser-media"}),
                  ({"playready": True, "emewmf": True}, {"web-platform-tests"}),
                  ({"vmpSigned": True, "emesigned": True}, {"web-platform-tests"}))},
    {"name": "windows11-64-24h2", "platform": "win", "builds": ("opt",),
     "env": dict(os="win", os_version="11.26100", arch="x86_64", processor="x86_64"),
     "suites": frozenset({"reftest", "crashtest"}), "variants": ()},
    {"name": "windows11-64-24h2-hw-ref", "platform": "win", "builds": ("opt",),
     "env": dict(os="win", os_version="11.26100", arch="x86_64", processor="x86_64"),
     "suites": frozenset({"mochitest-media"}),
     "variants": (({"mda_gpu": True}, {"mochitest-media"}),
                  ({"wmfme": True}, {"mochitest-media"}))},
    {"name": "windows11-32-25h2", "platform": "win", "builds": ("opt", "debug"),
     "env": dict(os="win", os_version="11.26200", arch="x86", processor="x86", bits=32),
     "suites": _DESKTOP - {"mochitest-plain"}, "variants": ()},
    {"name": "macosx1500-aarch64", "platform": "mac", "builds": ("opt", "debug"),
     "env": dict(os="mac", os_version="15.30", arch="aarch64", processor="aarch64"),
     "suites": _DESKTOP,
     "variants": (({"mda_gpu": True}, {"mochitest-media"}),
                  ({"vmpSigned": True, "emesigned": True}, {"web-platform-tests"}))},
    {"name": "macosx1015-64", "platform": "mac", "builds": ("opt", "debug"),
     "env": dict(os="mac", os_version="10.15", arch="x86_64", processor="x86_64"),
     "suites": frozenset({"mochitest-media", "crashtest", "xpcshell"}),
     "variants": (({"mda_gpu": True}, {"mochitest-media"}),)},
    {"name": "android-em-14-x86_64", "platform": "android", "builds": ("opt", "debug"),
     "env": dict(os="android", os_version="14", arch="x86_64", processor="x86_64",
                 is_emulator=True, fission=False),
     "suites": frozenset({"mochitest-media", "mochitest-plain", "xpcshell", "reftest",
                          "crashtest", "web-platform-tests"}), "variants": ()},
    {"name": "android-hw-a55-14-aarch64", "platform": "android", "builds": ("opt", "debug"),
     "env": dict(os="android", os_version="14", arch="aarch64", processor="aarch64",
                 fission=False),
     "suites": frozenset({"mochitest-media"}),
     "variants": (({"mda_gpu": True}, {"mochitest-media"}),)},
)

KNOWN_OS_VERSIONS = frozenset(c["env"]["os_version"] for c in CI_CONFIGS)

# Which suites can run a test, by kind. Plain mochitests under dom/media run in
# mochitest-media (subsuite = "media") or mochitest-plain; the artifact does not
# say which, so either counts.
KIND_SUITES = {
    "mochitest": {"mochitest-media", "mochitest-plain"},
    "browser": {"mochitest-browser-chrome", "mochitest-browser-media"},
    "chrome": {"mochitest-chrome"},
    "a11y": {"mochitest-a11y"},
    "xpcshell": {"xpcshell"},
    "reftest": {"reftest"},
    "crashtest": {"crashtest"},
    "wpt": {"web-platform-tests"},
}


def run_configs(platform: str, kind: str) -> list[dict]:
    """Every (config, build, variant) on `platform` that runs tests of `kind`.

    Each entry is {"name", "variant", "env"}; `variant` is None for the
    default run.
    """
    want = KIND_SUITES[kind]
    out = []
    for c in CI_CONFIGS:
        if c["platform"] != platform:
            continue
        runs = [(None, {})] if c["suites"] & want else []
        runs += [("+".join(sorted(k for k, v in flags.items() if v is True)), flags)
                 for flags, suites in c["variants"] if set(suites) & want]
        for variant, flags in runs:
            for build in c["builds"]:
                out.append({"name": c["name"], "variant": variant,
                            "env": dict(_BASE_ENV, **c["env"], **flags,
                                        debug=build == "debug", opt=build == "opt")})
    return out


def _reftest_env(env: dict) -> dict:
    """The reftest sandbox names for one configuration."""
    return dict(env, Android=env["os"] == "android", winWidget=env["os"] == "win",
                cocoaWidget=env["os"] == "mac", gtkWidget=env["os"] == "linux",
                isDebugBuild=env["debug"], is64Bit=env["bits"] == 64,
                appleSilicon=env["os"] == "mac" and env["arch"] == "aarch64",
                wayland=env.get("display") == "wayland", isCoverageBuild=False,
                geckoview=env["os"] == "android",
                AndroidVersion=34 if env["os"] == "android" else None)


def _conds(text) -> list[str]:
    if isinstance(text, list):
        return [c.strip() for c in text if c and c.strip()]
    return [c.strip() for c in (text or "").splitlines() if c.strip()]


def _config_result(skip_if, run_if, env) -> str:
    """`run`, `skip` (a skip-if matched) or `na` (a run-if excluded it)."""
    if any(eval_condition(c, env) for c in skip_if):
        return "skip"
    if run_if and not any(eval_condition(c, env) for c in run_if):
        return "na"
    return "run"


def classify(results: list[tuple[str | None, str]]) -> str:
    """Fold per-configuration results into one state for a platform.

    `results` is [(variant, run|skip|na)] over every configuration that
    schedules the test's suite. States:
      running          runs in a default configuration
      partial          runs in a default configuration, skipped in another
      variant_only     runs only in a variant (wmfme, mda_gpu, EME…)
      not_applicable   excluded only by run-if: scoped away by design
      disabled         a skip keeps it from running anywhere on the platform
      not_scheduled    no configuration runs the suite
    """
    if not results:
        return "not_scheduled"
    default = [r for v, r in results if v is None]
    if "run" in default:
        return "partial" if "skip" in default else "running"
    if any(r == "run" for _, r in results):
        return "variant_only"
    if all(r == "na" for _, r in results):
        return "not_applicable"
    return "disabled"


STATES = ("running", "partial", "variant_only", "disabled", "not_applicable",
          "not_scheduled", "unknown")
_RUNS = ("running", "partial", "variant_only")


def platform_state(skip_if, run_if, platform: str, kind: str) -> str:
    configs = run_configs(platform, kind)
    try:
        if kind in ("reftest", "crashtest"):
            return classify([(c["variant"], _config_result(skip_if, (), _reftest_env(c["env"])))
                             for c in configs])
        return classify([(c["variant"], _config_result(skip_if, run_if, c["env"]))
                         for c in configs])
    except ValueError:
        return "unknown"


def _empty_counts() -> dict:
    return {s: 0 for s in STATES}


def counted_total(counts: dict) -> int:
    """Tests that should run on the platform: excludes scoped-away and unscheduled."""
    return sum(counts[s] for s in _RUNS + ("disabled", "unknown"))


def run_share(counts: dict) -> float | None:
    total = counted_total(counts)
    return round(100 * sum(counts[s] for s in _RUNS) / total, 1) if total else None


def manifest_kind(manifest: str) -> str:
    name = manifest.rsplit("/", 1)[-1]
    if name.endswith(".list"):
        return "crashtest" if "crashtest" in name else "reftest"
    name = name.removesuffix(".toml")
    for kind in ("browser", "xpcshell", "chrome", "a11y"):
        if name.startswith(kind):
            return kind
    return "mochitest"


def known_identifiers() -> frozenset:
    sample = dict(_BASE_ENV, **CI_CONFIGS[0]["env"], debug=False, opt=True)
    names = set(sample) | set(_reftest_env(sample))
    for c in CI_CONFIGS:
        names |= set(c["env"])
        for flags, _ in c["variants"]:
            names |= set(flags)
    return frozenset(names)


def unknown_identifiers(conds: list[str], known: frozenset) -> set[str]:
    """Identifiers a condition uses that no modeled configuration defines.

    They evaluate to false, which is right for flags CI never sets and wrong
    for one it sets that is missing here; the fetcher prints them.
    """
    out = set()
    for c in conds:
        try:
            out |= {v for kind, v in _tokenize(c) if kind == "id" and v not in known}
        except ValueError:
            pass
    return out


def _unknown_os_versions(conds: list[str]) -> set[str]:
    out = set()
    for c in conds:
        for v in re.findall(r"os_version\s*==\s*['\"]([^'\"]+)['\"]", c):
            if v not in KNOWN_OS_VERSIONS:
                out.add(v)
    return out


def summarize_manifest_tests(tests: list[dict]) -> dict:
    """Per-platform states for in-scope TOML-manifest tests.

    `tests` are entries of the `test-info-all-tests.json` artifact. Reftest
    lists come through `summarize_reftests` instead, since the artifact
    keeps no reftest conditions; perftests do not run as CI tests.
    """
    by_platform = {p: _empty_counts() for p in PLATFORMS}
    by_kind: dict[str, dict] = {}
    listed, unparsed, unknown_versions = [], [], set()
    for t in tests:
        manifest = (t.get("manifest") or [""])[0]
        if not (in_playback_scope(t.get("test", "")) and manifest.endswith(".toml")
                and not manifest.endswith("perftest.toml")):
            continue
        kind = manifest_kind(manifest)
        k = by_kind.setdefault(kind, {"tests": 0, **{p: _empty_counts() for p in PLATFORMS}})
        k["tests"] += 1
        skip_if, run_if = _conds(t.get("skip-if")), _conds(t.get("run-if"))
        unknown_versions |= _unknown_os_versions(skip_if + run_if)
        states = {}
        for p in PLATFORMS:
            st = platform_state(skip_if, run_if, p, kind)
            states[p] = st
            by_platform[p][st] += 1
            k[p][st] += 1
            if st == "unknown":
                unparsed += [c for c in skip_if + run_if if c not in unparsed]
        if any(s in ("disabled", "variant_only", "unknown") for s in states.values()):
            listed.append({"test": t["test"], "manifest": manifest, "kind": kind,
                           "states": states, "skip_if": skip_if, "run_if": run_if})
    return {"total": sum(k["tests"] for k in by_kind.values()),
            "by_platform": by_platform, "by_kind": dict(sorted(by_kind.items())),
            "listed": listed, "unparsed": unparsed,
            "unknown_os_versions": sorted(unknown_versions)}


_REFTEST_COND = re.compile(r"\b(skip-if|fails-if|random-if|fuzzy-if|silentfail-if"
                           r"|pref|test-pref|ref-pref|asserts-if|require-or)"
                           r"\(((?:[^()]|\([^()]*\))*)\)")
_REFTEST_TYPES = ("==", "!=", "load", "script", "print")


def parse_reftest_lists(texts: dict[str, str]) -> list[dict]:
    """Tests in reftest / crashtest lists, with the skip-ifs that apply.

    `texts` maps a list path (repo-relative) to its contents. A `skip-if` on
    an `include` line applies to every test of the included list, so lists
    are walked from the ones nothing includes. A bare `skip` is `skip-if(true)`.
    """
    included = {}
    entries: dict[str, list] = {}
    for path, text in texts.items():
        here = path.rsplit("/", 1)[0]
        rows = []
        for line in text.splitlines():
            code = line.split("#", 1)[0].strip()
            if not code or code.startswith(("url-prefix", "default-preferences")):
                continue
            skips = [c for kind, c in _REFTEST_COND.findall(code) if kind == "skip-if"]
            bare = _REFTEST_COND.sub("", code).split()
            if "skip" in bare:
                skips.append("true")
            words = [w for w in bare if w not in ("skip", "fails", "random", "slow",
                                                   "needs-focus", "HTTP", "HTTP(..)")]
            if words[:1] == ["include"] and len(words) > 1:
                child = _norm(f"{here}/{words[1]}")
                included[child] = skips
                rows.append(("include", child, skips, []))
            elif words and words[0] in _REFTEST_TYPES and len(words) > 1:
                rows.append(("test", _norm(f"{here}/{words[1]}"), skips,
                             sorted(set(_BUG_RE.findall(line)))))
        entries[path] = rows

    out = []

    def walk(path, inherited, seen):
        if path in seen or path not in entries:
            return
        kind = manifest_kind(path)
        for row_kind, target, skips, bugs in entries[path]:
            if row_kind == "include":
                walk(target, inherited + skips, seen | {path})
            else:
                out.append({"test": target, "manifest": path, "kind": kind,
                            "skip_if": inherited + skips, "bugs": bugs})

    for path in sorted(entries):
        if path not in included:
            walk(path, [], set())
    return out


def reftest_includes(text: str, path: str) -> list[str]:
    """Repo paths of the lists that a reftest list includes."""
    here = path.rsplit("/", 1)[0]
    out = []
    for line in text.splitlines():
        words = _REFTEST_COND.sub("", line.split("#", 1)[0]).split()
        if "include" in words and words.index("include") + 1 < len(words):
            out.append(_norm(f"{here}/{words[words.index('include') + 1]}"))
    return out


def _norm(path: str) -> str:
    parts = []
    for p in path.split("/"):
        if p == "..":
            if parts:
                parts.pop()
        elif p and p != ".":
            parts.append(p)
    return "/".join(parts)


def summarize_reftests(tests: list[dict]) -> dict:
    by_platform = {p: _empty_counts() for p in PLATFORMS}
    by_kind: dict[str, dict] = {}
    listed = []
    for t in tests:
        if not in_playback_scope(t["manifest"]):
            continue
        k = by_kind.setdefault(t["kind"], {"tests": 0, **{p: _empty_counts() for p in PLATFORMS}})
        k["tests"] += 1
        states = {}
        for p in PLATFORMS:
            st = platform_state(t["skip_if"], (), p, t["kind"])
            states[p] = st
            by_platform[p][st] += 1
            k[p][st] += 1
        if any(s in ("disabled", "unknown") for s in states.values()):
            listed.append({"test": t["test"], "manifest": t["manifest"], "kind": t["kind"],
                           "states": states, "skip_if": t["skip_if"], "run_if": [],
                           "bugs": t.get("bugs") or []})
    return {"total": sum(k["tests"] for k in by_kind.values()),
            "by_platform": by_platform, "by_kind": dict(sorted(by_kind.items())),
            "listed": listed}


# ---------------------------------------------------------------- WPT

_BUG_RE = re.compile(r"(?:[Bb]ug\s*#?\s*|show_bug\.cgi\?id=|bugzil\.la/)(\d{5,8})")
_SHORT_BUG_RE = re.compile(r"\b[Bb]ug\s+(\d+)\b")


def _bugs_in(text: str) -> list[str]:
    return sorted(set(_BUG_RE.findall(text) or _SHORT_BUG_RE.findall(text)))


def _matching_entry(entries, env):
    """The first metadata entry whose condition holds for `env`, or None."""
    for e in entries or []:
        if not (isinstance(e, list) and e):
            continue
        cond = e[0]
        if cond is None or eval_condition(cond, env):
            return e
    return None


def summarize_wpt_metadata(summary: dict, files: dict[str, list[str]]) -> dict:
    """Per-platform states for every test file in the media WPT dirs.

    `summary` is `source-wpt-metadata-summary`'s `summary.json`; `files` maps
    each directory to its test files (paths relative to the WPT root).
    A file is disabled on a configuration when every variant of it (window,
    worker, `?query`) is disabled there, through its own `disabled` or a
    `__dir__.ini` of any parent directory; files with no metadata of their
    own inherit too. The cited bug is the one on the entry that matched.
    """
    def dir_entries(d):
        out = []
        while d:
            out.append((summary.get(d) or {}).get("disabled"))
            d = d.rsplit("/", 1)[0] if "/" in d else ""
        return [e for e in out if e]

    configs = {p: run_configs(p, "wpt") for p in PLATFORMS}
    out = {}
    for d, paths in files.items():
        counts = {p: _empty_counts() for p in PLATFORMS}
        flaky = {p: 0 for p in PLATFORMS}
        listed = []
        for path in sorted(paths):
            parent, base = path.rsplit("/", 1)
            node = summary.get(parent) or {}
            variants = [t for t in (node.get("_tests") or {}).values()
                        if t.get("_filename") == base] or [{}]
            parents = dir_entries(parent)
            states, bugs = {}, set()
            for p in PLATFORMS:
                results = []
                try:
                    for c in configs[p]:
                        hits = []
                        for v in variants:
                            hit = _matching_entry(v.get("disabled"), c["env"])
                            for entries in parents:
                                hit = hit or _matching_entry(entries, c["env"])
                            hits.append(hit)
                        if all(hits):
                            results.append((c["variant"], "skip"))
                            for h in hits:
                                bugs.update(_bugs_in(str(h[1]) if len(h) > 1 else ""))
                        else:
                            results.append((c["variant"], "run"))
                    st = classify(results)
                    if any(_matching_entry(v.get("intermittent"), c["env"])
                           for v in variants for c in configs[p]):
                        flaky[p] += 1
                except ValueError:
                    st = "unknown"
                states[p] = st
                counts[p][st] += 1
            if any(s in ("disabled", "variant_only", "unknown") for s in states.values()):
                listed.append({"test": path, "states": states, "bugs": sorted(bugs)})
        out[d] = {"tests": len(paths), "by_platform": counts,
                  "intermittent": flaky, "listed": listed}
    return out


# ---------------------------------------------------------------- staleness

def _quoted(s: str) -> list[str]:
    return re.findall(r'"([^"]*)"', s)


def skip_annotations(text: str, path: str) -> list[dict]:
    """Skip / fail / disabled annotations in one manifest, with cited bugs.

    A bug is cited when `Bug NNN` or a bugzilla URL is on the same line.
    """
    out = []

    def add(line_no, section, key, cond, line):
        out.append({"file": path, "line": line_no, "section": section, "key": key,
                    "cond": cond, "bugs": sorted(set(_BUG_RE.findall(line)))})

    lines = text.splitlines()
    if not path.endswith(".toml"):
        for n, line in enumerate(lines, 1):
            code = line.split("#", 1)[0]
            for kind, cond in re.findall(
                    r"\b(skip-if|fails-if|random-if)\(((?:[^()]|\([^()]*\))*)\)", code):
                add(n, None, kind, cond, line)
        return out

    section, inside = None, None
    for n, line in enumerate(lines, 1):
        s = line.strip()
        head = re.match(r"^\[(.*)\]$", s)
        if head and not inside:
            section = head.group(1).strip('"')
            continue
        m = re.match(r"^(skip-if|fail-if|disabled)\s*=\s*(.*)$", s)
        if m:
            key, rest = m.groups()
            if key == "disabled":
                add(n, section, key, "disabled", line)
                continue
            code = rest.split("#", 1)[0].strip()
            if code.startswith("[") and not code.endswith("]"):
                inside = key
            for c in _quoted(code):
                add(n, section, key, c, line)
            continue
        if inside:
            if s.startswith("]"):
                inside = None
                continue
            for c in _quoted(s.split("#", 1)[0])[:1]:
                add(n, section, inside, c, line)
    return out


def _parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


_CLOSED = ("RESOLVED", "VERIFIED", "CLOSED")

# Annotations that keep a test from running. fail-if / fails-if do not: the
# test runs, and when the bug is fixed CI reports an unexpected pass, so
# those clean themselves up. random-if accepts both outcomes and can go stale.
SKIP_KEYS = ("skip-if", "disabled", "random-if", "wpt-disabled")

# A FIXED bug whose own work was the disabling, or setting up a platform, is
# not evidence the cause went away. Matched on the bug summary.
_PROCESS_BUG = re.compile(
    r"\b(disable|skip|annotate|green up|run .+ on |add .+ platform|"
    r"new platform|enable .+ on |migrate|stand ?up)", re.I)


def is_process_bug(summary: str) -> bool:
    return bool(_PROCESS_BUG.search(summary or ""))


def stale_skips(annotations: list[dict], bugs: dict[str, dict], now: datetime) -> dict:
    """Which skips cite a closed bug, and how old the cited bugs are.

    `bugs` maps bug id (str) to a Bugzilla REST record with `status`,
    `resolution`, `creation_time`, `last_change_time` and `summary`.
    Only annotations in SKIP_KEYS are considered.
    """
    skips = [a for a in annotations if a["key"] in SKIP_KEYS]
    cite = [a for a in skips if a["bugs"]]
    candidates, closed, ages = [], 0, []
    for a in cite:
        info = [bugs[b] for b in a["bugs"] if b in bugs]
        if info:
            ages.append((now - _parse_ts(info[0]["creation_time"])).days)
        if any(b["status"] in _CLOSED for b in info):
            closed += 1
        fixed = next((b for b in info if b["status"] in _CLOSED
                      and b.get("resolution") == "FIXED"), None)
        if fixed:
            candidates.append({
                "kind": "wpt" if a["key"] == "wpt-disabled" else "manifest",
                "process_bug": is_process_bug(fixed["summary"]),
                "file": a["file"], "line": a["line"], "section": a["section"],
                "cond": a["cond"], "bug": fixed["id"], "summary": fixed["summary"],
                "closed_days": (now - _parse_ts(fixed["last_change_time"])).days,
            })
    candidates.sort(key=lambda c: -c["closed_days"])
    grouped: dict[tuple, dict] = {}
    for c in candidates:
        g = grouped.setdefault((c["kind"], c["bug"]), {
            "kind": c["kind"], "bug": c["bug"], "summary": c["summary"],
            "process_bug": c["process_bug"], "closed_days": c["closed_days"],
            "skips": []})
        g["skips"].append({k: c[k] for k in ("file", "line", "section", "cond")})
    strong = [c for c in candidates if not c["process_bug"]]
    return {
        "total": len(skips),
        "expected_failures": len(annotations) - len(skips),
        "cite_bug": len(cite),
        "no_bug": len(skips) - len(cite),
        "cite_closed": closed,
        "candidates": candidates,
        "candidate_bugs": list(grouped.values()),
        "candidates_by_kind": {
            k: sum(c["kind"] == k for c in strong) for k in ("manifest", "wpt")},
        "process_bug_skips": len(candidates) - len(strong),
        "median_bug_age_days": statistics.median(ages) if ages else None,
    }


def attach_skip_reasons(listed: list[dict], annotations: list[dict]) -> list[dict]:
    """Add the cited bugs of a listed test's own (or DEFAULT) skip lines."""
    by_key: dict[tuple, set] = {}
    for a in annotations:
        if a["key"] in SKIP_KEYS and a["bugs"]:
            by_key.setdefault((a["file"], a["section"]), set()).update(a["bugs"])
    for t in listed:
        name = t["test"][len(t["manifest"].rsplit("/", 1)[0]) + 1:]
        t["bugs"] = sorted(by_key.get((t["manifest"], name), set())
                           | by_key.get((t["manifest"], "DEFAULT"), set()))
    return listed


# ---------------------------------------------------------------- intermittents

def platform_family(platform: str) -> str:
    for prefix, fam in (("android", "android"), ("windows", "windows"),
                        ("macosx", "mac"), ("linux", "linux")):
        if platform.startswith(prefix):
            return fam
    return "other"


_INTERMITTENT_FAMILIES = ("windows", "linux", "android", "mac")

# Stockwell's "disable-recommended" bar: 150 classified failures in 21 days.
# The fetcher uses the same 21-day window so the bar applies unchanged.
STOCKWELL_WINDOW_DAYS = 21
STOCKWELL_DISABLE_FAILURES = 150


def summarize_intermittents(bugs: list[dict], counts: dict[int, int],
                            rows_by_bug: dict[int, list[dict]], now: datetime,
                            old_days: int = 365) -> dict:
    """Open intermittent bugs in media components and how much they fire.

    `counts` is Treeherder's per-bug failure count for the window;
    `rows_by_bug` holds `failuresbybug` rows for the bugs that were fetched
    (the top ones), which is where the platform split comes from.
    """
    firing = sorted((b for b in bugs if counts.get(b["id"])),
                    key=lambda b: -counts[b["id"]])
    old = [b for b in bugs if (now - _parse_ts(b["creation_time"])).days > old_days]
    by_platform = {f: 0 for f in _INTERMITTENT_FAMILIES}
    for rows in rows_by_bug.values():
        for r in rows:
            fam = platform_family(r.get("platform", ""))
            if fam in by_platform:
                by_platform[fam] += 1
    stockwell: dict[str, int] = {}
    for b in bugs:
        for tag in re.findall(r"\[stockwell ([^\]]+)\]", b.get("whiteboard") or ""):
            stockwell[tag] = stockwell.get(tag, 0) + 1

    def row(b):
        return {"id": b["id"], "summary": b["summary"], "component": b["component"],
                "failures": counts.get(b["id"], 0),
                "age_days": (now - _parse_ts(b["creation_time"])).days}

    return {
        "open": len(bugs),
        "firing": len(firing),
        "failures": sum(counts[b["id"]] for b in firing),
        "old_open": len(old),
        "old_firing": [row(b) for b in firing
                       if (now - _parse_ts(b["creation_time"])).days > old_days],
        "top": [row(b) for b in firing[:15]],
        "over_stockwell": [row(b) for b in firing
                           if counts[b["id"]] >= STOCKWELL_DISABLE_FAILURES],
        "by_platform": by_platform,
        "platform_sample": len(rows_by_bug),
        "stockwell": stockwell,
    }


# ---------------------------------------------------------------- interop

def interop_by_dir(results: dict[str, dict[str, list[int]]], dirs) -> dict:
    """Subtest pass rate per browser and Firefox-only failing tests per dir.

    `results` maps browser -> wpt.fyi summary (`{"/dir/test.html": [pass, total]}`).
    Rates and the test count cover only tests present in all three runs. A
    Firefox-only failure is one of those that fully passes in Chrome and
    Safari but not in Firefox.
    """
    out = {}
    browsers = ("firefox", "chrome", "safari")
    for d in dirs:
        prefix = f"/{d}/"
        sets = {b: {k: v for k, v in (results.get(b) or {}).items()
                    if k.startswith(prefix)} for b in browsers}
        # Rates over tests every browser ran: harness errors drop tests from
        # one browser's run, which would otherwise shift its denominator.
        common = set(sets["firefox"]).intersection(sets["chrome"], sets["safari"])
        rates = {}
        for b in browsers:
            passed = sum(sets[b][t][0] for t in common)
            total = sum(sets[b][t][1] for t in common)
            rates[b] = round(100 * passed / total, 1) if total else None
        full = lambda v: v[1] > 0 and v[0] == v[1]  # noqa: E731
        ff_only = [t for t in common if not full(sets["firefox"][t])
                   and full(sets["chrome"][t]) and full(sets["safari"][t])]
        out[d] = {**rates, "tests": len(common),
                  "firefox_only": len(ff_only), "firefox_only_tests": sorted(ff_only)}
    return out


# ---------------------------------------------------------------- coverage

# Coverage platform names in the relman bucket; there is no macOS build.
COVERAGE_PLATFORMS = {"all": "all", "linux": "linux", "win": "windows",
                      "android": "android"}

_TEST_DIR_RE = re.compile(
    r"/(test|tests|gtest|mochitest|fuzz|fake-cdm|gmp-plugin-openh264)/")
_THIRD_PARTY = (
    "dom/media/gmp/rlz/", "dom/media/gmp/widevine-adapter/content_decryption_module",
    "dom/media/platforms/ffmpeg/ffmpeg5", "dom/media/platforms/ffmpeg/ffmpeg6",
    "dom/media/platforms/ffmpeg/libav5", "dom/media/webvtt/vtt.sys.mjs",
)


def _coverage_files(node: dict, prefix: str):
    for name, child in (node.get("children") or {}).items():
        path = f"{prefix}/{name}"
        if "children" in child:
            yield from _coverage_files(child, path)
        else:
            yield path, child["linesCovered"], child["linesTotal"]


def coverage_area(path: str) -> str:
    parts = path.split("/")
    if len(parts) == 3:
        return "(top-level)"
    if parts[2] == "platforms" and len(parts) > 4:
        return "platforms/" + parts[3]
    return parts[2]


def _pct(c, t):
    return round(100 * c / t, 1) if t else None


def summarize_coverage(trees: dict[str, dict], low_min_lines: int = 50,
                       low_below_pct: float = 20.0, low_cap: int = 25) -> dict:
    """Playback line coverage per platform and area from relman coverage trees.

    `trees` maps a key of COVERAGE_PLATFORMS to the decoded `<plat>:all.json`
    tree. Test code and vendored code are left out.
    """
    out = {"platforms": {}, "areas": {}, "low_coverage": []}
    for key, tree in trees.items():
        media = (((tree.get("children") or {}).get("dom") or {}).get("children") or {}).get("media")
        if not media:
            continue
        files = [f for f in _coverage_files(media, "dom/media")
                 if in_playback_scope(f[0]) and not _TEST_DIR_RE.search(f[0])
                 and not f[0].startswith(_THIRD_PARTY)]
        cov, tot = sum(f[1] for f in files), sum(f[2] for f in files)
        out["platforms"][key] = {"covered": cov, "total": tot, "pct": _pct(cov, tot)}
        areas: dict[str, list[int]] = {}
        for path, c, t in files:
            a = areas.setdefault(coverage_area(path), [0, 0])
            a[0] += c
            a[1] += t
        for name, (c, t) in areas.items():
            out["areas"].setdefault(name, {"lines": 0})[key] = _pct(c, t)
            if key == "all":
                out["areas"][name]["lines"] = t
        if key == "all":
            low = sorted(((p, c, t) for p, c, t in files
                          if t >= low_min_lines and 100 * c / t < low_below_pct),
                         key=lambda f: -(f[2] - f[1]))
            out["low_coverage_count"] = len(low)
            out["low_coverage"] = [{"path": p, "covered": c, "total": t,
                                    "pct": _pct(c, t)} for p, c, t in low[:low_cap]]
    out["areas"] = dict(sorted(out["areas"].items(),
                               key=lambda kv: (kv[1].get("all") is None, kv[1].get("all") or 0)))
    return out


# ---------------------------------------------------------------- view

# A source older than this when the page is built is flagged on the page.
STALE_SOURCE_DAYS = 8


def _share_row(counts: dict) -> dict:
    return {**counts, "counted": counted_total(counts), "share": run_share(counts)}


def _merge(*count_dicts) -> dict:
    out = _empty_counts()
    for c in count_dicts:
        for k in STATES:
            out[k] += c.get(k, 0)
    return out


def source_ages(sources: dict, fetched_at: str) -> dict:
    """Days from each source's own date to the fetch, and which are stale."""
    now = _parse_ts(fetched_at)
    ages = {}
    for name, info in sources.items():
        date = (info or {}).get("date")
        if date:
            ages[name] = (now - _parse_ts(date if "T" in date else date + "T00:00:00Z")).days
    return {"ages": ages,
            "stale": sorted(n for n, d in ages.items() if d > STALE_SOURCE_DAYS)}


_SECTIONS = ("wpt", "reftests", "stale", "intermittents", "interop", "coverage")


def build_testhealth_view(raw: dict | None) -> dict | None:
    """Shape the stored payload for the page.

    Gecko-harness tests (manifests and reftest lists) and WPT are kept as two
    separate shares per platform: they differ in size and in what a disabled
    test means, and pooling them let the larger one decide the ranking.
    """
    if not raw or not raw.get("manifest"):
        return None
    m, r, wpt = raw["manifest"], raw.get("reftests") or {}, raw.get("wpt") or {}
    scorecard = []
    for p in PLATFORMS:
        gecko = _merge(m["by_platform"][p], (r.get("by_platform") or {}).get(p, {}))
        w = _merge(*(d["by_platform"][p] for d in wpt.values()))
        scorecard.append({
            "platform": p, "label": PLATFORM_LABELS[p],
            "gecko": _share_row(gecko),
            "wpt": _share_row(w) if wpt else None,
            "wpt_intermittent": sum(d["intermittent"][p] for d in wpt.values()) if wpt else None,
            "line_coverage": (((raw.get("coverage") or {}).get("platforms") or {})
                              .get(p) or {}).get("pct"),
            "intermittent_failures": ((raw.get("intermittents") or {})
                                      .get("by_platform") or {}).get(
                                          {"win": "windows"}.get(p, p)),
        })
    rows = []
    for family, src in (("Gecko harness", m), ("Gecko harness", r)):
        for kind, k in (src.get("by_kind") or {}).items():
            rows.append({"family": family, "name": kind, "tests": k["tests"],
                         "by_platform": {p: _share_row(k[p]) for p in PLATFORMS}})
    for d, w in wpt.items():
        rows.append({"family": "Web platform tests", "name": d, "tests": w["tests"],
                     "by_platform": {p: _share_row(w["by_platform"][p]) for p in PLATFORMS}})
    listed = (m.get("listed") or []) + (r.get("listed") or []) + [
        {**t, "kind": "wpt", "manifest": d} for d, w in wpt.items() for t in w["listed"]]
    sources = raw.get("sources") or {}
    return {
        "fetched_at": raw.get("fetched_at"),
        "revision": raw.get("revision"),
        "sources": sources,
        "freshness": source_ages(sources, raw["fetched_at"]) if raw.get("fetched_at") else None,
        "missing": [s for s in _SECTIONS if raw.get(s) is None],
        "scorecard": scorecard,
        "rows": rows,
        "listed": listed,
        "configs": [{"name": c["name"], "platform": c["platform"],
                     "builds": list(c["builds"]), "suites": sorted(c["suites"]),
                     "variants": ["+".join(sorted(k for k, v in f.items() if v is True))
                                  for f, _ in c["variants"]]}
                    for c in CI_CONFIGS],
        "warnings": raw.get("warnings") or [],
        "stale": raw.get("stale"),
        "intermittents": raw.get("intermittents"),
        "interop": raw.get("interop"),
        "coverage": raw.get("coverage"),
    }
