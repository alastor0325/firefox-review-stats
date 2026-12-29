"""Test health per platform — the Tests subview of Media Health.

Answers: **on each platform, how much of the media test suite really guards
the code, and what should the team fix first?** The reasons behind each
section, with the evidence, are in docs/test-health-rationale.md.

Four decisions shape it.

**Conditions are evaluated against a model of CI, not against a platform
name.** The configurations are read from the task graph that CI schedules
(`configs_from_tasks` over `target-tasks.json`, variant flags from
`variants.yml`), so they match CI instead of a hand-kept list.
A test is disabled on a platform only when a skip keeps it from running in
every configuration there. A test that only a variant runs, or that a run-if
scopes to another platform, is a different state and not a loss.

**Gecko-harness tests and WPT are two shares, never pooled.** They differ in
size and in what "disabled" means; pooled, the larger suite set the ranking.

**Conditions are parsed, never `eval`ed.** Manifest, wptrunner and reftest
conditions share a small grammar. An unknown identifier is false, as in
manifestparser; the fetcher reports every one, because a flag CI sets and
this model lacks silently reads as false (`webrtc` once did).

**A skip is a re-enable lead when every bug it cites is closed and one is
RESOLVED FIXED.** It is a weak lead when the bug was the disabling or a
platform set-up itself, or when the reftest line has several annotations. fail-if is not a
skip: the test runs, and CI reports the unexpected pass.
"""

import re
import statistics
from datetime import datetime

PLATFORMS = ("linux", "win", "mac", "android")
PLATFORM_LABELS = {"linux": "Linux", "win": "Windows", "mac": "macOS",
                   "android": "Android"}

# dom/media/tests holds the WebRTC mochitests and crashtests: owned by the
# WebRTC team even though the path is under the playback review scope.
_EXCLUDED = ("dom/media/webrtc/", "dom/media/systemservices/", "dom/media/tests/")

# Media WPT directories owned by the playback team (dom/media/webaudio and
# dom/media/webvtt are in scope, so their WPT directories are too).
WPT_DIRS = (
    "media-source", "webcodecs", "encrypted-media", "media-capabilities",
    "html/semantics/embedded-content/media-elements", "mediasession",
    "webaudio", "webvtt", "audio-output",
)


# Bugzilla components whose WPT directories are media tests. The map is
# testing/web-platform/moz.build, Firefox's own ownership record.
MEDIA_WPT_COMPONENTS = ("Audio/Video: Playback", "Audio/Video: Web Codecs",
                        "Audio/Video: Recording", "Web Audio")
# Media specs whose WPT directory moz.build files under another component.
MEDIA_WPT_EXTRA = {"media-capabilities": "WebRTC: Audio/Video",
                   "html/semantics/embedded-content/media-elements": "DOM: Core & HTML"}


def media_wpt_dirs(moz_build: str) -> dict[str, str]:
    """{WPT directory: Bugzilla component} for media, from moz.build."""
    out, current = {}, None
    for line in moz_build.splitlines():
        if m := re.match(r'\s*with Files\("tests/([^"*]+)/\*\*"\)', line):
            current = m.group(1)
        elif current and (m := re.search(r'BUG_COMPONENT\s*=\s*\("Core",\s*"([^"]+)"\)', line)):
            if m.group(1) in MEDIA_WPT_COMPONENTS:
                out[current] = m.group(1)
            current = None
    out.update({d: c for d, c in MEDIA_WPT_EXTRA.items() if d not in out})
    return dict(sorted(out.items()))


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
                 webrtc=True, repeat=False, e10s=True, nogpu=False,
                 isolated_process=False, msix=False, openh264=False,
                 release_or_beta=False,
                 **{"verify-standalone": False})

# Builds whose skips are not a loss of platform coverage: sanitizers,
# coverage, and builds that repeat another one.
_SKIPPED_BUILD_TAGS = ("ccov", "asan", "tsan", "nightlyasrelease", "artifact",
                       "mingwclang", "devedition", "clang-trunk", "appservices")

# Suites, longest first so a prefix never wins.
SUITES = ("mochitest-browser-media", "mochitest-browser-chrome", "mochitest-media",
          "mochitest-chrome", "mochitest-plain", "mochitest-a11y",
          "web-platform-tests-webcodecs", "web-platform-tests-eme",
          "web-platform-tests", "xpcshell", "reftest", "crashtest")

MEDIA_SUITES = ("mochitest-media", "mochitest-browser-media", "web-platform-tests-eme",
                "web-platform-tests-webcodecs", "reftest", "crashtest")

# Variant flags whose mozinfo name means "this is off".
_NEGATED_MOZINFO = {"nofis": "fission", "1proc": "e10s"}
# wptrunner run-info a variant sets (wptrunner/browsers/firefox.py):
# eme-wmf enables media.eme.playready.enabled, eme-signed runs a signed build.
# openh264 provides the GMP plugin, which sets wptrunner's `openh264`.
_WPT_RUN_INFO = {"emewmf": {"playready": True}, "emesigned": {"vmpSigned": True},
                 "openh264": {"openh264": True}}


def parse_variants_yml(text: str) -> dict[str, dict]:
    """{suffix: {"name", "mozinfo", "tags"}} from taskcluster's variants.yml.

    Reads only top-level blocks and their `suffix`, `mozinfo` and
    `MOZHARNESS_TEST_TAG` fields; a full YAML parser is not a dependency here.
    """
    out, name, block = {}, None, {}

    def flush():
        if name and block.get("suffix"):
            out[block["suffix"]] = {"name": name, "mozinfo": block.get("mozinfo"),
                                    "tags": block.get("tags", [])}

    in_tags = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if m := re.match(r"^([A-Za-z0-9][\w-]*):\s*(#.*)?$", line):
            flush()
            name, block, in_tags = m.group(1), {}, False
            continue
        s = line.strip()
        if m := re.match(r'^(suffix|mozinfo):\s*"?([^"]*)"?\s*$', s):
            block[m.group(1)] = m.group(2) or None
            in_tags = False
        elif s.startswith("MOZHARNESS_TEST_TAG:"):
            in_tags = True
        elif in_tags and (m := re.match(r'^-\s*"?([^"]+)"?$', s)):
            block.setdefault("tags", []).append(m.group(1))
        elif in_tags and not s.startswith("-"):
            in_tags = False
    flush()
    return out


# The `version` string of WPT run_info per mac os_version, from the
# wptreport.json of CI jobs (macosx1500: "OS X 15.3") and from the WPT
# metadata that CI writes (macosx1015: "OS X 10.15.7").
_MAC_VERSION_STRING = {"15.30": "OS X 15.3", "10.15": "OS X 10.15.7"}

_MAC_OS_VERSION = {"1500": "15.30"}


def platform_env(platform_key: str) -> tuple[str, str, dict] | None:
    """(platform, config name, mozinfo) for a taskcluster test platform.

    Returns None for builds that do not count (see _SKIPPED_BUILD_TAGS) and
    for platforms this view does not model.
    """
    if any(f"-{t}" in platform_key for t in _SKIPPED_BUILD_TAGS):
        return None
    name = re.sub(r"-(shippable|qr|lite)\b", "", platform_key)
    if m := re.match(r"linux(\d\d)(\d\d)-(64|aarch64)(-wayland)?$", name):
        arch = "x86_64" if m.group(3) == "64" else "aarch64"
        return "linux", name, dict(os="linux", os_version=f"{m.group(1)}.{m.group(2)}",
                                   version=f"Ubuntu {m.group(1)}.{m.group(2)}",
                                   arch=arch, processor=arch,
                                   display="wayland" if m.group(4) else "x11")
    if m := re.match(r"windows(\d+)-(64|32|aarch64)-(\w+?)(-hw-ref)?$", name):
        arch = {"64": "x86_64", "32": "x86", "aarch64": "aarch64"}[m.group(2)]
        build = {"24h2": "26100", "25h2": "26200"}.get(m.group(3), m.group(3))
        # WPT run_info reports the NT version, 10.0.<build>, on Windows 11 too.
        return "win", name, dict(os="win", os_version=f"{m.group(1)}.{build}", arch=arch,
                                 version=f"10.0.{build}" if build.isdigit() and len(build) == 5
                                 else None,
                                 processor=arch, bits=32 if arch == "x86" else 64)
    if m := re.match(r"macosx(\d\d)(\d\d)-(64|aarch64)(-vms)?$", name):
        arch = "x86_64" if m.group(3) == "64" else "aarch64"
        # mozinfo carries the real minor version, which the label rounds:
        # macosx1500 workers report 15.30.
        version = _MAC_OS_VERSION.get(m.group(1) + m.group(2),
                                      f"{int(m.group(1))}.{m.group(2)}")
        return "mac", name, dict(os="mac", os_version=version, arch=arch,
                                 version=_MAC_VERSION_STRING.get(version),
                                 processor=arch, macos_vm=bool(m.group(4)),
                                 macosVm=bool(m.group(4)))
    if m := re.match(r"android-(em|hw-\w+)-(\d+)(?:-\d+)?-(x86_64|aarch64|arm7)$", name):
        arch = {"arm7": "arm"}.get(m.group(3), m.group(3))
        return "android", name, dict(os="android", os_version=m.group(2), version=m.group(2),
                                     arch=arch,
                                     processor=arch, is_emulator=m.group(1) == "em",
                                     fission=False)
    return None


def parse_task_label(label: str, variants: dict[str, dict]) -> dict | None:
    """Split `test-<platform>/<build>-<suite>[-<variant>…][-<chunk>]`.

    `variants` maps a variant suffix to {"mozinfo", "tags"} from
    variants.yml. Returns None when the label is not a test of a known suite
    or carries a suffix that is not a known variant.
    """
    if not label.startswith("test-") or "/" not in label:
        return None
    platform_key, rest = label[5:].split("/", 1)
    build, _, rest = rest.partition("-")
    if build not in ("opt", "debug"):
        return None
    rest = re.sub(r"-\d+$", "", rest.removeprefix("geckoview-"))
    suite = next((s for s in SUITES if rest == s or rest.startswith(s + "-")), None)
    if not suite:
        return None
    tail = rest[len(suite) + 1:]
    suffixes, known = [], sorted(variants, key=len, reverse=True)
    while tail:
        hit = next((v for v in known if tail == v or tail.startswith(v + "-")), None)
        if not hit:
            return None
        suffixes.append(hit)
        tail = tail[len(hit) + 1:]
    return {"platform_key": platform_key, "build": build, "suite": suite,
            "variants": suffixes}


def configs_from_tasks(labels: list[str], variants: dict[str, dict]) -> list[dict]:
    """The configurations CI schedules, one per (platform, build, suite, variant)."""
    seen, out = {}, []
    for label in labels:
        t = parse_task_label(label, variants)
        if not t:
            continue
        pe = platform_env(t["platform_key"])
        if not pe:
            continue
        platform, name, env = pe
        variant = "+".join(t["variants"]) or None
        key = (name, t["build"], t["suite"], variant)
        label = re.sub(r"-\d+$", "", label)
        if key in seen:
            seen[key]["labels"] = sorted(set(seen[key]["labels"]) | {label})
            continue
        flags, tags = {}, []
        for v in t["variants"]:
            if v in _NEGATED_MOZINFO:
                flags[_NEGATED_MOZINFO[v]] = False
            elif variants[v].get("mozinfo"):
                flags[variants[v]["mozinfo"]] = True
            flags.update(_WPT_RUN_INFO.get(v, {}))
            tags += variants[v].get("tags") or []
        seen[key] = {"platform": platform, "name": name, "build": t["build"],
                    "suite": t["suite"], "variant": variant, "tags": sorted(set(tags)),
                    "labels": [label],
                    "env": {**_BASE_ENV, **env, **flags, "debug": t["build"] == "debug",
                            "opt": t["build"] == "opt"}}
        out.append(seen[key])
    return sorted(out, key=lambda c: (c["platform"], c["name"], c["suite"],
                                      c["variant"] or "", c["build"]))


def harness_suites(kind: str, subsuite: str | None = None, wpt_dir: str | None = None) -> set:
    """The taskcluster suites that run a test of this kind."""
    if kind == "mochitest":
        return {"mochitest-media"} if subsuite == "media" else {"mochitest-plain"}
    if kind == "browser":
        return ({"mochitest-browser-media"} if (subsuite or "").startswith("media")
                else {"mochitest-browser-chrome"})
    if kind == "wpt":
        if wpt_dir == "encrypted-media":
            return {"web-platform-tests-eme"}
        if wpt_dir == "webcodecs":
            return {"web-platform-tests-webcodecs", "web-platform-tests"}
        return {"web-platform-tests"}
    return {{"chrome": "mochitest-chrome", "a11y": "mochitest-a11y"}.get(kind, kind)}


def run_configs(configs: list[dict], platform: str, suites: set,
                tags: frozenset = frozenset()) -> list[dict]:
    """Configurations on `platform` that run a test in `suites` with `tags`.

    A variant restricted to a tag (wmfme: media-engine-compatible, mda-gpu:
    media-gpu) only runs tests that carry it.
    """
    return [c for c in configs if c["platform"] == platform and c["suite"] in suites
            and all(t in tags for t in c["tags"])]


def _reftest_env(env: dict) -> dict:
    """The reftest sandbox names for one configuration."""
    return dict(env, Android=env["os"] == "android", winWidget=env["os"] == "win",
                cocoaWidget=env["os"] == "mac", gtkWidget=env["os"] == "linux",
                isDebugBuild=env["debug"], is64Bit=env["bits"] == 64,
                appleSilicon=env["os"] == "mac" and env["arch"] == "aarch64",
                wayland=env.get("display") == "wayland", isCoverageBuild=False,
                geckoview=env["os"] == "android",
                AndroidVersion=34 if env["os"] == "android" else None,
                ThreadSanitizer=env["tsan"], AddressSanitizer=env["asan"])


def _conds(text) -> list[str]:
    if isinstance(text, list):
        return [c.strip() for c in text if c and c.strip()]
    return [c.strip() for c in (text or "").splitlines() if c.strip()]


def _config_result(skip_if, run_if, env) -> str:
    """`run`, `skip` (a skip-if matched) or `na` (a run-if excluded it).

    run-if is read first: a configuration that run-if excludes was never
    meant to run the test, whatever its skip-ifs say.
    """
    if run_if and not any(eval_condition(c, env) for c in run_if):
        return "na"
    if any(eval_condition(c, env) for c in skip_if):
        return "skip"
    return "run"


def classify(results: list[tuple[str | None, str]]) -> str:
    """Fold per-configuration results into one state for a platform.

    `results` is [(variant, run|skip|na)] over every configuration that
    schedules the test's suite. States:
      running          runs in a default (no-variant) configuration
      partial          runs in a default configuration, skipped in another
      variant_only     runs, but only in variants (nofis, swr, wmfme, mda-gpu…)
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


def platform_state(skip_if, run_if, configs: list[dict], reftest: bool = False) -> str:
    """One test's state over `configs` (already filtered to its platform)."""
    try:
        return classify([(c["variant"], _config_result(
            skip_if, run_if, _reftest_env(c["env"]) if reftest else c["env"]))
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


def manifest_meta(text: str) -> dict:
    """`subsuite` and per-section `subsuites` and `tags` of a TOML manifest.

    A section's own `subsuite` overrides the DEFAULT one: such a test runs
    in another task.
    """
    subsuite, subsuites, tags, section = None, {}, {}, "DEFAULT"
    for line in text.splitlines():
        s = line.split("#", 1)[0].strip()
        if m := re.match(r"^\[(.*)\]$", s):
            section = m.group(1).strip('"')
        elif m := re.match(r'^subsuite\s*=\s*"([^"]*)"', s):
            if section == "DEFAULT":
                subsuite = m.group(1)
            else:
                subsuites[section] = m.group(1)
        elif m := re.match(r"^tags\s*=\s*(.*)$", s):
            words = " ".join(re.findall(r'"([^"]*)"', m.group(1))).split()
            tags.setdefault(section, set()).update(words)
    return {"subsuite": subsuite, "subsuites": subsuites, "tags": tags}


def _subsuite(meta: dict, section: str) -> str | None:
    return (meta.get("subsuites") or {}).get(section, meta.get("subsuite"))


# Test directories that the build leaves out on some platforms, as the
# run-if that the moz.build condition amounts to.
NOT_BUILT = {
    # dom/media/webspeech/moz.build: DIRS += ["recognition"] only when
    # MOZ_WIDGET_TOOLKIT != "android".
    "dom/media/webspeech/recognition/": "os != 'android'",
}


def build_scoping(path: str) -> list[str]:
    return [c for prefix, c in NOT_BUILT.items() if path.startswith(prefix)]


def is_wpt_crashtest(path: str) -> bool:
    """A WPT crashtest: `-crash` in the file name, or under a `crashtests` dir."""
    base = path.rsplit("/", 1)[-1]
    return "-crash." in base or "/crashtests/" in f"/{path}"


def drop_foreign_dir_disables(summary: dict, upstream_dir_ini: dict[str, str]) -> dict:
    """Remove a directory `disabled` that the upstream metadata does not have.

    The WPT metadata summary merges `testing/web-platform/meta/<dir>` and
    `testing/web-platform/mozilla/meta/<dir>` under one key, so a
    `__dir__.ini` of the `_mozilla` tree reads as if it disabled the
    upstream directory. `upstream_dir_ini` maps a directory to the text of
    its upstream `__dir__.ini` ("" when there is none).
    """
    out = dict(summary)
    for d, text in upstream_dir_ini.items():
        node = out.get(d)
        if node and node.get("disabled") and not re.search(r"(?m)^disabled\s*:", text):
            out[d] = {k: v for k, v in node.items() if k != "disabled"}
    return out


def _test_tags(meta: dict, section: str) -> frozenset:
    t = meta.get("tags") or {}
    return frozenset(t.get("DEFAULT", set()) | t.get(section, set()))


def known_identifiers(configs: list[dict]) -> frozenset:
    names = set(_BASE_ENV)
    for c in configs:
        names |= set(c["env"]) | set(_reftest_env(c["env"]))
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


def _unknown_os_versions(conds: list[str], known: set) -> set[str]:
    out = set()
    for c in conds:
        for v in re.findall(r"os_version\s*==\s*['\"]([^'\"]+)['\"]", c):
            if v not in known:
                out.add(v)
    return out


def _by_platform(configs):
    return {p: [c for c in configs if c["platform"] == p] for p in PLATFORMS}


def summarize_manifest_tests(tests: list[dict], configs: list[dict],
                             metas: dict[str, dict]) -> dict:
    """Per-platform states for in-scope TOML-manifest tests.

    `tests` are entries of the `test-info-all-tests.json` artifact; `metas`
    maps a manifest path to its `manifest_meta`. A manifest without meta is
    taken to have no subsuite and no tags.
    """
    per_platform = _by_platform(configs)
    known_versions = {c["env"]["os_version"] for c in configs}
    by_platform = {p: _empty_counts() for p in PLATFORMS}
    by_kind: dict[str, dict] = {}
    listed, unparsed, unknown_versions, by_suite = [], [], set(), {}
    for t in tests:
        manifest = (t.get("manifest") or [""])[0]
        if not (in_playback_scope(t.get("test", "")) and manifest.endswith(".toml")
                and not manifest.endswith("perftest.toml")):
            continue
        kind = manifest_kind(manifest)
        meta = metas.get(manifest) or {}
        section = t["test"][len(manifest.rsplit("/", 1)[0]) + 1:]
        suites = harness_suites(kind, _subsuite(meta, section))
        tags = _test_tags(meta, section)
        k = by_kind.setdefault(kind, {"tests": 0, **{p: _empty_counts() for p in PLATFORMS}})
        k["tests"] += 1
        for su in suites:
            by_suite[su] = by_suite.get(su, 0) + 1
        skip_if, run_if = _conds(t.get("skip-if")), _conds(t.get("run-if"))
        skip_if, scoping = split_scoping(skip_if)
        scoping += build_scoping(t["test"])
        if scoping:
            # Both must hold: the manifest's run-if and the scoping skip-ifs.
            run_if = [" && ".join(f"({c})" for c in (
                [" || ".join(f"({r})" for r in run_if)] if run_if else []) + scoping)]
        unknown_versions |= _unknown_os_versions(skip_if + run_if, known_versions)
        states = {}
        for p in PLATFORMS:
            st = platform_state(skip_if, run_if, run_configs(per_platform[p], p, suites, tags))
            states[p] = st
            by_platform[p][st] += 1
            k[p][st] += 1
            if st == "unknown":
                unparsed += [c for c in skip_if + run_if if c not in unparsed]
        # A test with no condition that runs only in variants does so because
        # of how CI schedules its suite (Linux mochitest-media); that is shown
        # once in the runs table, not per test.
        if any(s in ("disabled", "unknown") for s in states.values()) or (
                (skip_if or run_if) and "variant_only" in states.values()):
            listed.append({"test": t["test"], "manifest": manifest, "kind": kind,
                           "states": states, "skip_if": skip_if, "run_if": run_if})
    return {"total": sum(k["tests"] for k in by_kind.values()),
            "by_platform": by_platform, "by_kind": dict(sorted(by_kind.items())),
            "listed": listed, "unparsed": unparsed, "by_suite": by_suite,
            "unknown_os_versions": sorted(unknown_versions)}


_ANNOTATION = re.compile(r"\b([A-Za-z][\w-]*)\(((?:[^()]|\([^()]*\))*)\)")
_REFTEST_TYPES = ("==", "!=", "load", "script", "print")
_REFTEST_FLAGS = ("skip", "fails", "random", "slow", "needs-focus", "silentfail",
                  "HTTP", "HTTP(..)")


def _reftest_words(code: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Annotations `name(arg)` and the remaining words of one list line."""
    annotations = _ANNOTATION.findall(code)
    return annotations, _ANNOTATION.sub(" ", code).split()


def parse_reftest_lists(texts: dict[str, str]) -> list[dict]:
    """Tests in reftest / crashtest lists, with the skip-ifs that apply.

    `texts` maps a list path (repo-relative) to its contents. A `skip-if` on
    an `include` line applies to every test of the included list, so lists
    are walked from the ones nothing includes. A bare `skip` is
    `skip-if(true)`. Every `name(…)` annotation (fuzzy, fuzzy-if, pref,
    asserts…) is removed before the test type is read.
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
            annotations, bare = _reftest_words(code)
            skips = [arg for name, arg in annotations if name == "skip-if"]
            if "skip" in bare:
                skips.append("true")
            words = [w for w in bare if w not in _REFTEST_FLAGS]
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
        _, words = _reftest_words(line.split("#", 1)[0])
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


_NEGATION = re.compile(r"^!\s*(\w+|\([^()]*\)|/(?:\\/|[^/])+/\.test\(\w+\))$")
_NOT_EQUAL = re.compile(r"^\(?\s*(\w+)\s*!=\s*(['\"][^'\"]*['\"])\s*\)?$")


def _positive(part: str) -> str | None:
    """`x` for `!x`, `os == 'a'` for `os != 'a'`, else None."""
    if _NEGATION.match(part):
        return part[1:].strip()
    if m := _NOT_EQUAL.match(part):
        return f"{m.group(1)} == {m.group(2)}"
    return None


def split_scoping(skip_if: list[str]) -> tuple[list[str], list[str]]:
    """Separate skip-ifs that only say "run on X" from real skips.

    Reftest lists have no run-if, so `skip-if(!winWidget)` is how a list
    scopes a test to Windows; TOML manifests do the same with
    `skip-if = os != 'android'`. A skip-if whose every `||` part is a
    negation becomes the run-if of their conjunction; that is by design,
    not a loss.
    """
    skips, run_if = [], []
    for c in skip_if:
        parts = [_positive(p.strip()) for p in c.split("||")]
        if all(parts):
            run_if.append(" && ".join(parts))
        else:
            skips.append(c)
    return skips, run_if


# When one test is on several lines, its best line decides its state.
_STATE_RANK = ("running", "partial", "variant_only", "unknown", "disabled",
               "not_applicable", "not_scheduled")


def summarize_reftests(tests: list[dict], configs: list[dict]) -> dict:
    """Per-platform states for reftest / crashtest entries, one per test.

    A test listed on several lines (different references or conditions) is
    one test, as the test-info artifact counts it.
    """
    per_platform = _by_platform(configs)
    by_platform = {p: _empty_counts() for p in PLATFORMS}
    by_kind: dict[str, dict] = {}
    merged: dict[str, dict] = {}
    for t in tests:
        if not in_playback_scope(t["manifest"]):
            continue
        skips, run_if = split_scoping(t["skip_if"])
        states = {p: platform_state(skips, run_if, run_configs(per_platform[p], p, {t["kind"]}),
                                    reftest=True) for p in PLATFORMS}
        prev = merged.get(t["test"])
        if prev:
            for p in PLATFORMS:
                if _STATE_RANK.index(states[p]) < _STATE_RANK.index(prev["states"][p]):
                    prev["states"][p] = states[p]
            prev["skip_if"] += [c for c in skips if c not in prev["skip_if"]]
            prev["bugs"] = sorted(set(prev["bugs"]) | set(t.get("bugs") or []))
            continue
        merged[t["test"]] = {"test": t["test"], "manifest": t["manifest"], "kind": t["kind"],
                             "states": states, "skip_if": skips, "run_if": run_if,
                             "bugs": t.get("bugs") or []}
    listed = []
    for t in merged.values():
        k = by_kind.setdefault(t["kind"], {"tests": 0, **{p: _empty_counts() for p in PLATFORMS}})
        k["tests"] += 1
        for p in PLATFORMS:
            by_platform[p][t["states"][p]] += 1
            k[p][t["states"][p]] += 1
        if any(s in ("disabled", "unknown") for s in t["states"].values()):
            listed.append(t)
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


def summarize_wpt_metadata(summary: dict, files: dict[str, list[str]],
                           configs: list[dict]) -> dict:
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

    per_platform = _by_platform(configs)
    out = {}
    for d, paths in files.items():
        suites = harness_suites("wpt", wpt_dir=d)
        cfgs = {p: run_configs(per_platform[p], p, suites) for p in PLATFORMS}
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
                    for c in cfgs[p]:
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
                           for v in variants for c in cfgs[p]):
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


# ------------------------------------------------------- media tasks

# The CI tasks that run only media tests, with their Treeherder symbol.
MEDIA_TASKS = {"mochitest-media": "mda", "mochitest-browser-media": "mda-bc",
               "web-platform-tests-eme": "eme", "web-platform-tests-webcodecs": "codecs"}
TASK_WPT_DIRS = {"encrypted-media": "web-platform-tests-eme",
                 "webcodecs": "web-platform-tests-webcodecs"}
# macOS 10.15 (Intel) and macOS 15 (Apple Silicon) have different jobs.
GROUPS = ("linux", "win", "mac1015", "mac", "android")
GROUP_LABELS = {"linux": "Linux", "win": "Windows", "mac1015": "macOS 10.15",
                "mac": "macOS 15 (Apple Silicon)", "android": "Android"}


def platform_group(config: dict) -> str:
    if config["platform"] == "mac":
        return "mac1015" if config["name"].startswith("macosx1015") else "mac"
    return config["platform"]


def gecko_task_entries(tests: list[dict], metas: dict[str, dict]) -> list[dict]:
    """In-scope TOML-manifest tests that a media task runs."""
    out = []
    for t in tests:
        manifest = (t.get("manifest") or [""])[0]
        if not (in_playback_scope(t.get("test", "")) and manifest.endswith(".toml")):
            continue
        meta = metas.get(manifest) or {}
        section = t["test"][len(manifest.rsplit("/", 1)[0]) + 1:]
        task = next((s for s in harness_suites(manifest_kind(manifest), _subsuite(meta, section))
                     if s in MEDIA_TASKS), None)
        if not task:
            continue
        skip_if, run_if = _conds(t.get("skip-if")), _conds(t.get("run-if"))
        skip_if, scoping = split_scoping(skip_if)
        scoping += build_scoping(t["test"])
        if scoping:
            run_if = [" && ".join(f"({c})" for c in (
                [" || ".join(f"({r})" for r in run_if)] if run_if else []) + scoping)]
        out.append({"test": t["test"], "task": task, "tags": _test_tags(meta, section),
                    "skip_if": skip_if, "run_if": run_if,
                    "manifest": manifest, "section": section})
    return out


def wpt_task_entries(summary: dict, files: dict[str, list[str]]) -> list[dict]:
    """WPT files that a media task runs, with the metadata that disables them."""
    out = []
    for d, task in TASK_WPT_DIRS.items():
        for path in sorted(files.get(d) or []):
            # The task runs testharness tests only; crashtests have their own task.
            if is_wpt_crashtest(path):
                continue
            parent, base = path.rsplit("/", 1)
            node = summary.get(parent) or {}
            variants = [t for t in (node.get("_tests") or {}).values()
                        if t.get("_filename") == base] or [{}]
            parents, cur = [], parent
            while cur:
                e = (summary.get(cur) or {}).get("disabled")
                if e:
                    parents.append(e)
                cur = cur.rsplit("/", 1)[0] if "/" in cur else ""
            out.append({"test": path, "task": task, "tags": frozenset(),
                        "wpt": (variants, parents)})
    return out


def entry_result(entry: dict, env: dict) -> str:
    """`run`, `skip` or `na` for one test in one configuration."""
    if "wpt" in entry:
        variants, parents = entry["wpt"]
        disabled = all(_matching_entry(v.get("disabled"), env)
                       or any(_matching_entry(p, env) for p in parents) for v in variants)
        return "skip" if disabled else "run"
    return _config_result(entry["skip_if"], entry["run_if"], env)


def summarize_tasks(entries: list[dict], configs: list[dict], list_cap: int = 60) -> dict:
    """Per platform group: how many media-task tests run in the normal job.

    A test applies to a group when some job of its task there could run it
    (not excluded by run-if everywhere). It runs in the normal job when a
    no-variant job runs it. Otherwise it is disabled (a skip-if or WPT
    metadata stops it in the normal job), not scheduled (the task has only
    variant jobs here), variant by design (run-if keeps it out of the
    normal job) or unknown (a condition the evaluator cannot read).
    """
    by_group: dict[str, dict] = {}
    for g in GROUPS:
        gcfg = [c for c in configs if platform_group(c) == g and c["suite"] in MEDIA_TASKS]
        tasks, tot = {}, dict.fromkeys(
            ("applicable", "normal", "disabled", "not_scheduled", "by_design", "unknown"), 0)
        for task in MEDIA_TASKS:
            tcfg = [c for c in gcfg if c["suite"] == task]
            if not tcfg:
                tasks[task] = {"state": "absent"}
                continue
            jobs: dict = {}
            for c in tcfg:
                j = jobs.setdefault(c["variant"], {"variant": c["variant"], "configs": [],
                                                   "labels": set(), "searches": set(),
                                                   "tags": c["tags"]})
                j["configs"].append(c)
                j["labels"].update(c.get("labels") or [])
                for lb in c.get("labels") or []:
                    i = lb.find(task)
                    if i > 0:
                        j["searches"].add(lb[:i + len(task)])
            has_normal = None in jobs
            counts = dict.fromkeys(tot, 0)
            run_by_job = {v: 0 for v in jobs}
            scope_by_job = {v: 0 for v in jobs}
            only_variant, skipped_in_variant = [], []
            not_here, by_design_list, disabled_list = [], [], []
            for e in (x for x in entries if x["task"] == task):
                res = {}
                try:
                    # The manifest decides if the test applies here; a job
                    # limited to a tag (mda-gpu, wmfme) does not.
                    if all(entry_result(e, c["env"]) == "na" for c in tcfg):
                        not_here.append(e["test"])
                        continue
                    for v, j in jobs.items():
                        rs = [entry_result(e, c["env"]) for c in j["configs"]
                              if all(t in e["tags"] for t in c["tags"])]
                        res[v] = ("run" if "run" in rs else "skip" if "skip" in rs
                                  else "na" if rs else "absent")
                except ValueError:
                    counts["applicable"] += 1
                    counts["unknown"] += 1
                    continue
                normal = res.get(None)
                by_design = normal == "na" and any(r == "run" for r in res.values())
                for v, r in res.items():
                    run_by_job[v] += r == "run"
                    scope_by_job[v] += r != "absent" and not (by_design and r == "na")
                if by_design:
                    counts["by_design"] += 1
                    by_design_list.append({"test": e["test"], "variants": sorted(
                        v for v, r in res.items() if v is not None and r == "run")})
                    continue
                counts["applicable"] += 1
                if normal == "run":
                    counts["normal"] += 1
                    if any(r == "skip" for v, r in res.items() if v is not None):
                        skipped_in_variant.append(e["test"])
                elif has_normal and normal == "skip":
                    counts["disabled"] += 1
                    disabled_list.append(e["test"])
                elif has_normal:
                    # Excluded from the normal job by run-if, and no variant
                    # runs it either: nothing on this platform runs it.
                    counts["disabled"] += 1
                    disabled_list.append(e["test"])
                else:
                    counts["not_scheduled"] += 1
                if normal != "run" and any(r == "run" for v, r in res.items() if v is not None):
                    only_variant.append(e["test"])
            norm = run_by_job.get(None, 0)
            tasks[task] = {
                "state": "ok" if has_normal else "variants_only",
                **counts, "rate": _pct(counts["normal"], counts["applicable"]),
                "jobs": sorted(({"variant": v, "run": n, "scope": scope_by_job[v],
                                 "vs_normal": None if v is None else n - norm,
                                 "labels": sorted(jobs[v]["labels"]),
                                 "tags": jobs[v]["tags"],
                                 "searches": sorted(jobs[v]["searches"])}
                                for v, n in run_by_job.items()),
                               key=lambda j: (j["variant"] is not None, j["variant"] or "")),
                "only_variant": len(only_variant), "only_variant_list": only_variant[:list_cap],
                "skipped_in_variant": len(skipped_in_variant),
                "skipped_in_variant_list": skipped_in_variant[:list_cap],
                "not_here": len(not_here), "not_here_list": not_here,
                "by_design_list": by_design_list, "disabled_list": disabled_list}
            for k in tot:
                tot[k] += counts[k]
        by_group[g] = {**tot, "rate": _pct(tot["normal"], tot["applicable"]), "tasks": tasks}
    return {"tasks": MEDIA_TASKS, "groups": by_group, "labels": GROUP_LABELS,
            "tests": {t: sum(1 for e in entries if e["task"] == t) for t in MEDIA_TASKS}}


def test_def_lines(entries: list[dict], wanted: set[str], texts: dict[str, str]) -> dict:
    """{test: {path, line}}: where each wanted test is defined.

    A manifest test points at its section header; a WPT test at its file.
    """
    out = {}
    for e in entries:
        if e["test"] not in wanted:
            continue
        m = e.get("manifest")
        if not m:
            out[e["test"]] = {"path": e["test"], "line": None}
            continue
        pat = re.compile(r'^\[\s*"?' + re.escape(e["section"]) + r'"?\s*\]\s*$')
        line = next((i for i, ln in enumerate((texts.get(m) or "").splitlines(), 1)
                     if pat.match(ln)), None)
        out[e["test"]] = {"path": m if line else e["test"], "line": line}
    return out


# ---------------------------------------------------------------- staleness

def _quoted(s: str) -> list[str]:
    return re.findall(r'"([^"]*)"', s)


def skip_annotations(text: str, path: str) -> list[dict]:
    """Skip / fail / disabled annotations in one manifest, with cited bugs.

    A bug is cited when `Bug NNN` or a bugzilla URL is on the same line.
    """
    out = []

    def add(line_no, section, key, cond, line, ambiguous=False):
        out.append({"file": path, "line": line_no, "section": section, "key": key,
                    "cond": cond, "bugs": sorted(set(_BUG_RE.findall(line))),
                    "ambiguous": ambiguous})

    lines = text.splitlines()
    if not path.endswith(".toml"):
        for n, line in enumerate(lines, 1):
            code = line.split("#", 1)[0]
            annotations, bare = _reftest_words(code)
            # One trailing comment covers the whole line; with several
            # annotations it cannot say which one its bug is about.
            ambiguous = len(annotations) + sum(w in _REFTEST_FLAGS for w in bare) > 1
            for kind, cond in annotations:
                if kind in ("skip-if", "fails-if", "random-if"):
                    add(n, None, kind, cond, line, ambiguous)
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

# A FIXED bug whose own work was the disabling, a platform set-up, or adding
# the test is not evidence that the cause went away. Matched on the summary.
_PROCESS_BUG = re.compile(
    r"\b(disable|skip|annotate|green up|run .+ on |add .+ platform|"
    r"new platform|enable .+ on |migrate|stand ?up|(mochi)?tests? for|add (a )?tests?)",
    re.I)


def is_process_bug(summary: str) -> bool:
    return bool(_PROCESS_BUG.search(summary or ""))


_LANDING = re.compile(r"Pushed by|hg\.mozilla\.org/|github\.com/mozilla-firefox/firefox/commit")
_DISABLING = re.compile(r"\b(disabl|skip|annotat|mark(ed|s)? .{0,40}(fail|intermittent|random))", re.I)


def landed_a_disable(comments: list[str]) -> bool:
    """Whether a landing comment on the bug (pulsebot, Lando) disables or skips."""
    return any(_LANDING.search(c) and _DISABLING.search(c) for c in comments)


def weak_reason(annotation: dict, fixed: dict) -> str | None:
    """Why a fixed-bug lead is weak, or None when it is a strong lead.

    A bug is FIXED when its patch landed; for an intermittent bug that patch
    is often the skip itself (Stockwell's `[stockwell disabled]`).
    """
    if annotation.get("ambiguous"):
        return "the line has several annotations; the bug may be about another one"
    if "stockwell disabled" in (fixed.get("whiteboard") or "").lower():
        return "sheriffs closed the bug by disabling the test ([stockwell disabled])"
    if fixed.get("landed_disable"):
        return "a patch that landed on the bug disables or skips the test"
    if re.search(r"intermittent|perma|frequent", fixed.get("summary") or "", re.I):
        return "an intermittent-failure bug is often closed by the skip itself"
    if is_process_bug(fixed["summary"]):
        return "the bug was the disabling, a platform set-up or the test itself"
    return None


DORMANT_YEARS = 5


def stale_skips(annotations: list[dict], bugs: dict[str, dict], now: datetime) -> dict:
    """Which skips cite a closed bug, and how old the cited bugs are.

    `bugs` maps bug id (str) to a Bugzilla REST record with `status`,
    `resolution`, `creation_time`, `last_change_time` and `summary`.
    Only annotations in SKIP_KEYS are considered.
    """
    skips = [a for a in annotations if a["key"] in SKIP_KEYS]
    cite = [a for a in skips if a["bugs"]]
    candidates, closed, ages, dormant = [], 0, [], {}
    for a in cite:
        info = [bugs[b] for b in a["bugs"] if b in bugs]
        if info:
            ages.append((now - _parse_ts(info[0]["creation_time"])).days)
        if any(b["status"] in _CLOSED for b in info):
            closed += 1
        # Every cited bug open and untouched for years: nobody is working
        # towards re-enabling, so the skip is forgotten.
        if info and len(info) == len(a["bugs"]) and all(
                b["status"] not in _CLOSED and
                (now - _parse_ts(b["last_change_time"])).days > 365 * DORMANT_YEARS
                for b in info):
            for b in info:
                g = dormant.setdefault(b["id"], {
                    "bug": b["id"], "summary": b["summary"],
                    "idle_days": (now - _parse_ts(b["last_change_time"])).days, "skips": []})
                g["skips"].append({k: a[k] for k in ("file", "line", "section", "cond")})
        # Every cited bug must be closed: a skip citing one fixed and one
        # open bug is still waiting on the open one.
        if not info or len(info) < len(a["bugs"]) or any(
                b["status"] not in _CLOSED for b in info):
            continue
        fixed = next((b for b in info if b.get("resolution") == "FIXED"), None)
        if fixed:
            weak = weak_reason(a, fixed)
            candidates.append({
                "kind": "wpt" if a["key"] == "wpt-disabled" else "manifest",
                "process_bug": weak is not None, "weak_reason": weak,
                "file": a["file"], "line": a["line"], "section": a["section"],
                "cond": a["cond"], "bug": fixed["id"], "summary": fixed["summary"],
                "closed_days": (now - _parse_ts(fixed.get("cf_last_resolved")
                                                or fixed["last_change_time"])).days,
            })
    candidates.sort(key=lambda c: -c["closed_days"])
    grouped: dict[tuple, dict] = {}
    for c in candidates:
        g = grouped.setdefault((c["kind"], c["bug"]), {
            "kind": c["kind"], "bug": c["bug"], "summary": c["summary"],
            "process_bug": c["process_bug"], "weak_reason": c["weak_reason"],
            "closed_days": c["closed_days"],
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
        "dormant_bugs": sorted(dormant.values(), key=lambda g: -len(g["skips"])),
        "dormant_skips": sum(len(g["skips"]) for g in dormant.values()),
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


_CRASH_BUG = re.compile(r"assert|sanitizer|crash|leak|\bSUMMARY:|hang|shutdown", re.I)


def intermittent_kind(summary: str) -> str:
    """`test` for a bug about one test, `crash` for an assertion, crash or
    sanitizer failure that fires across many tests.

    Sheriffs disable a test for a `test` bug; a `crash` bug over the bar
    needs a code fix instead, since disabling one test does not stop it.
    """
    return "crash" if _CRASH_BUG.search(summary or "") else "test"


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
                "failures": counts.get(b["id"], 0), "kind": intermittent_kind(b["summary"]),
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

def wpt_fyi_counts(entry: dict) -> list[int]:
    """[passed, total] for one test, as wpt.fyi counts it.

    This is the default (subtest) view of wpt.fyi's results page. A test
    with subtests counts its subtests. A test with none (a reftest, a
    crashtest) counts as one, which passes only when its status is PASS. A
    test with no status is not counted.
    """
    c = entry["c"]
    if c[1] or not entry.get("s"):
        return list(c)
    return [int(entry["s"] == "P"), 1]


def interop_by_dir(results: dict[str, dict[str, list[int]]], dirs) -> dict:
    """Subtest pass rate per browser and Firefox-only failing tests per dir.

    `results` maps browser -> `{"/dir/test.html": [pass, total]}`, counted
    by `wpt_fyi_counts`. Each browser's counts cover its own run, as on
    wpt.fyi. A Firefox-only failure is a test that every run has and that
    fully passes in every other engine in `results` but not in Firefox.
    """
    out = {}
    others = [b for b in ("chrome", "safari", "edge") if b in results]
    browsers = ("firefox", *others)
    for d in dirs:
        prefix = f"/{d}/"
        sets = {b: {k: v for k, v in (results.get(b) or {}).items()
                    if k.startswith(prefix)} for b in browsers}
        common = set(sets["firefox"]).intersection(*(sets[b] for b in others))
        rates, subtests = {}, {}
        for b in browsers:
            passed = sum(v[0] for v in sets[b].values())
            total = sum(v[1] for v in sets[b].values())
            rates[b] = round(100 * passed / total, 1) if total else None
            subtests[b] = [passed, total]
        full = lambda v: v[1] > 0 and v[0] == v[1]  # noqa: E731
        ff_only = [t for t in common if not full(sets["firefox"][t])
                   and all(full(sets[b][t]) for b in others)]
        out[d] = {**rates, "subtests": subtests, "tests": len(common),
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


def coverage_suites(labels: list[str], variants: dict[str, dict]) -> dict:
    """{platform: {suite: [variant or "default"]}} for media suites on ccov builds.

    Coverage only counts what the coverage build runs: a media suite that
    the ccov build does not schedule reads as untested code, not as a
    missing test.
    """
    out: dict[str, dict[str, set]] = {}
    for label in labels:
        t = parse_task_label(label, variants)
        if not t or "-ccov" not in t["platform_key"] or t["suite"] not in MEDIA_SUITES:
            continue
        pe = platform_env(t["platform_key"].replace("-ccov", ""))
        if not pe:
            continue
        out.setdefault(pe[0], {}).setdefault(t["suite"], set()).add(
            "+".join(t["variants"]) or "default")
    return {p: {su: sorted(v) for su, v in sorted(d.items())} for p, d in sorted(out.items())}


def wpt_conditions(summary: dict, dirs) -> list[str]:
    """Every `disabled` condition in the media WPT metadata."""
    out = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "disabled" and isinstance(v, list):
                    out.extend(e[0] for e in v if isinstance(e, list) and e and e[0])
                else:
                    walk(v)
    for k, v in summary.items():
        if any(k == d or k.startswith(d + "/") for d in dirs):
            walk(v)
    return out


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
    # An area no coverage build ever executes is most likely not built in
    # any tested configuration (e.g. OMX); it is listed, not ranked.
    out["never_run_areas"] = sorted(
        n for n, a in out["areas"].items()
        if all(v in (None, 0.0) for k, v in a.items() if k != "lines"))
    for n in out["never_run_areas"]:
        out["areas"].pop(n)
    out["areas"] = dict(sorted(out["areas"].items(),
                               key=lambda kv: (kv[1].get("all") is None, kv[1].get("all") or 0)))
    return out


# ------------------------------------------------------- robustness

# Suites that only check that nothing crashed: a line only they reach is
# executed but its result is never checked. `build` is code run while
# packaging, not by a test.
NO_CHECK_SUITES = frozenset({"crashtest", "web-platform-tests-crashtest", "build", "source-test"})


def _coverage_lines(node: dict, prefix: str):
    for name, child in (node.get("children") or {}).items():
        path = f"{prefix}/{name}"
        if "children" in child:
            yield from _coverage_lines(child, path)
        elif "coverage" in child:
            yield path, [i for i, v in enumerate(child["coverage"]) if v and v > 0]


def _media_subtree(tree: dict) -> dict:
    return (((tree.get("children") or {}).get("dom") or {}).get("children") or {}).get("media") or {}


# Areas whose main checking suite is a separate WPT suite. When the coverage
# bucket has no file for that suite, the area's checks are invisible.
AREA_SUITES = {"webcodecs": "web-platform-tests-webcodecs", "eme": "web-platform-tests-eme"}


def coverage_depth(suite_trees, file_cap: int = 15, area_suites=AREA_SUITES) -> dict:
    """How many test suites reach each covered playback line.

    `suite_trees` yields (suite, decoded `all:<suite>.json` tree). A line
    only no-check suites reach is "reached, not checked"; a line one suite
    reaches is lost if that suite stops running.
    """
    by_line: dict[str, dict[int, set]] = {}
    seen = set()
    for suite, tree in suite_trees:
        seen.add(suite)
        if suite == "all":
            continue
        for path, hit in _coverage_lines(_media_subtree(tree), "dom/media"):
            if (not in_playback_scope(path) or _TEST_DIR_RE.search(path)
                    or path.startswith(_THIRD_PARTY)):
                continue
            lines = by_line.setdefault(path, {})
            for i in hit:
                lines.setdefault(i, set()).add(suite)
    no_file = {a: su for a, su in area_suites.items() if su not in seen}
    areas: dict[str, dict] = {}
    files, sole = [], {}
    for path, lines in by_line.items():
        area = coverage_area(path)
        a = areas.setdefault(area, {"covered": 0, "no_check": 0, "one_suite": 0})
        nc = sum(1 for ss in lines.values() if ss <= NO_CHECK_SUITES)
        one = [next(iter(ss)) for ss in lines.values() if len(ss) == 1]
        a["covered"] += len(lines)
        a["no_check"] += nc
        a["one_suite"] += len(one)
        if area in no_file:
            a["missing_suite"] = no_file[area]
            continue
        for su in one:
            sole[su] = sole.get(su, 0) + 1
        if nc:
            files.append({"path": path, "covered": len(lines), "no_check": nc})
    tot = {k: sum(a[k] for a in areas.values() if "missing_suite" not in a)
           for k in ("covered", "no_check", "one_suite")}
    for a in [tot, *areas.values()]:
        a["no_check_pct"] = _pct(a["no_check"], a["covered"])
        a["one_suite_pct"] = _pct(a["one_suite"], a["covered"])
    return {"total": tot,
            "areas": dict(sorted(areas.items(), key=lambda kv: -kv[1]["no_check"])),
            "sole_suite": dict(sorted(sole.items(), key=lambda kv: -kv[1])),
            "no_check_files": sorted(files, key=lambda f: -f["no_check"])[:file_cap]}


_FIX_COMMIT_RE = re.compile(r"https://github\.com/mozilla-firefox/firefox/commit/([0-9a-f]{7,40})")
_TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|gtest|mochitest|crashtests?|reftests?|fuzztest)/|^testing/web-platform/(?!meta/)"
    r"|(^|/)test_[^/]*$")


def fix_commits(comments: list[dict]) -> list[str]:
    """GitHub commit hashes pulsebot posted for landings on the bug."""
    out = []
    for c in comments:
        if (c.get("creator") or "").startswith("pulsebot"):
            out += [h for h in _FIX_COMMIT_RE.findall(c.get("text") or "") if h not in out]
    return out


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH_RE.search(path))


_CI_SUMMARY = re.compile(r"intermittent|perma\b|perma |wpt expectation", re.I)
_BUILD_SUMMARY = re.compile(
    r"build (fail|error)|fails? to (build|compile)|\berror: |undefined (reference|symbol)"
    r"|non-unified build", re.I)
# Summaries in the format sanitizers and debug assertions print: a fuzzer
# or a sanitizer build found the bug, not a person using Firefox.
_TOOL_SUMMARY = re.compile(
    r"^(assertion failure|threadsanitizer|addresssanitizer|undefinedbehaviorsanitizer"
    r"|memorysanitizer|heap[- ]use[- ]after[- ]free|(stack|heap)[- ]buffer[- ]overflow"
    r"|use[- ]after[- ]free|hit moz_crash)", re.I)
FUZZING_ACCOUNTS = frozenset({"bugmon@mozilla.tld"})


def regression_found_by(bug: dict) -> str:
    """Where a regression was found: CI, a build, fuzzing or sanitizers,
    crash reports, or a person."""
    kw = set(bug.get("keywords") or [])
    summary = bug.get("summary") or ""
    if kw & {"intermittent-failure", "perf-alert"} or _CI_SUMMARY.search(summary):
        return "ci"
    if _BUILD_SUMMARY.search(summary):
        return "build"
    if ("bugmon" in (bug.get("whiteboard") or "") or "fuzzblocker" in kw
            or bug.get("creator") in FUZZING_ACCOUNTS or _TOOL_SUMMARY.search(summary)):
        return "fuzzing"
    if bug.get("cf_crash_signature"):
        return "crash"
    return "report"


def summarize_regressions(bugs: list[dict], files_by_bug: dict[str, list[str] | None],
                          list_cap: int = 20) -> dict:
    """Regressions filed in media components, and whether their fix added a test.

    A regression not found by CI got past the tests. `files_by_bug` maps a
    fixed bug to the files its landings changed (None: no landing found).
    """
    found: dict[str, int] = {}
    escaped = []
    for b in bugs:
        if b.get("resolution") not in ("FIXED", ""):
            continue
        how = regression_found_by(b)
        found[how] = found.get(how, 0) + 1
        # A build break has no test to escape: the build itself is the check.
        if how not in ("ci", "build"):
            escaped.append((b, how))
    fixed = [(b, how) for b, how in escaped if b.get("resolution") == "FIXED"]
    with_test, without, unknown = 0, [], 0
    for b, how in fixed:
        files = files_by_bug.get(str(b["id"]))
        if files is None:
            unknown += 1
        elif any(is_test_path(f) for f in files):
            with_test += 1
        else:
            without.append({"id": b["id"], "summary": b.get("summary", ""),
                            "component": b.get("component", ""), "found_by": how})
    checked = with_test + len(without)
    return {"filed": sum(found.values()), "found_by": found, "escaped": len(escaped),
            "fixed": len(fixed), "with_test": with_test, "without_test": len(without),
            "unknown": unknown, "with_test_pct": _pct(with_test, checked),
            "without_list": without[:list_cap]}


_FUZZ_TARGET_RE = re.compile(r"MOZ_(?:MEDIA_FUZZER\((\w+)\)|FUZZING_INTERFACE_RAW\([^,]*,\s*\w+,\s*(\w+)\))")


def fuzz_targets(texts: dict[str, str]) -> list[dict]:
    """libFuzzer targets declared in the given source files."""
    out = []
    for path, text in texts.items():
        for macro, raw in _FUZZ_TARGET_RE.findall(text or ""):
            name = f"Media{macro}" if macro else raw
            if not name.startswith(("Media_", "Media#")):
                out.append({"name": name, "path": path})
    return out


def summarize_mutation(records: list[dict], reached: dict[tuple, bool | None],
                       scope: str) -> dict:
    """Extreme-mutation results per function (Vera-Perez et al. 2018).

    A function whose every valid mutant survived is pseudo-tested if tests
    reach it, untested if they do not. `reached` maps (path, line) of the
    function's signature to whether the coverage build ran its body (None:
    not known). Only reached functions count in the share.
    """
    by_fn: dict[tuple, dict] = {}
    for r in records:
        e = by_fn.setdefault((r["path"], r["line"]), {"function": r["function"], "results": []})
        e["results"].append(r["result"])
    rows = []
    for (path, line), e in by_fn.items():
        valid = [x for x in e["results"] if x not in ("invalid", "flaky")]
        if not valid:
            state = "invalid"
        elif all(x == "survived" for x in valid):
            state = {True: "pseudo", False: "untested"}.get(reached.get((path, line)), "unknown")
        elif any(x == "survived" for x in valid):
            state = "partial"
        else:
            state = "tested"
        rows.append({"path": path, "line": line, "function": e["function"], "state": state})
    counts = {k: sum(1 for r in rows if r["state"] == k)
              for k in ("tested", "partial", "pseudo", "untested", "unknown", "invalid")}
    n = counts["tested"] + counts["partial"] + counts["pseudo"]
    return {"scope": scope, "functions": n, "survived": counts["pseudo"],
            "survived_pct": _pct(counts["pseudo"], n), "counts": counts,
            "mutants": len(records),
            "invalid": sum(1 for r in records if r["result"] == "invalid"),
            "flaky": sum(1 for r in records if r["result"] == "flaky"),
            "rows": sorted(rows, key=lambda r: (r["state"] != "pseudo", r["path"], r["line"]))}


# ---------------------------------------------------------------- view

# A source older than this when the page is built is flagged on the page.
STALE_SOURCE_DAYS = 8


def default_share(counts: dict) -> float | None:
    """Share of counted tests that run in a default (no-variant) configuration."""
    total = counted_total(counts)
    return round(100 * (counts["running"] + counts["partial"]) / total, 1) if total else None


def _share_row(counts: dict) -> dict:
    return {**counts, "counted": counted_total(counts), "share": run_share(counts),
            "default_share": default_share(counts)}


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
    # wpt.fyi runs come when each engine uploads; the WPT table shows their
    # dates, so an old run is not flagged as a stale source.
    return {"ages": ages,
            "stale": sorted(n for n, d in ages.items()
                            if d > STALE_SOURCE_DAYS and n != "interop")}


_SECTIONS = ("wpt", "reftests", "stale", "intermittents", "interop", "coverage",
             "coverage_depth", "regressions", "fuzz")




def media_runs(configs: list[dict]) -> dict:
    """Per platform: which media suites CI runs, in which variants and builds.

    This is where a platform's shipping path shows: a decoder or CDM that is
    only exercised in one variant, or in none.
    """
    out: dict[str, dict] = {p: {} for p in PLATFORMS}
    for c in configs:
        if c["suite"] not in MEDIA_SUITES:
            continue
        key = f"{c['suite']}|{c['variant'] or ''}"
        e = out[c["platform"]].setdefault(key, {"suite": c["suite"], "variant": c["variant"],
                                                "tags": c["tags"], "builds": set(),
                                                "configs": set()})
        e["builds"].add(c["build"])
        e["configs"].add(c["name"])
    return {p: sorted(({**e, "builds": sorted(e["builds"]), "configs": sorted(e["configs"])}
                       for e in v.values()),
                      key=lambda e: (MEDIA_SUITES.index(e["suite"]), e["variant"] or ""))
            for p, v in out.items()}


def ci_jobs(configs: list[dict], suite_tests: dict[str, int]) -> dict:
    """Per platform, the CI jobs that run dom/media Gecko-harness tests.

    One entry per (suite, variant): its builds, task labels (chunk number
    removed, so a Treeherder search finds every chunk) and whether it is a
    default job. `suite_tests` maps a suite to how many in-scope tests it
    runs; suites with none are left out.
    """
    out: dict[str, dict] = {p: {} for p in PLATFORMS}
    for c in configs:
        if c["suite"] not in suite_tests:
            continue
        e = out[c["platform"]].setdefault((c["suite"], c["variant"] or ""), {
            "suite": c["suite"], "variant": c["variant"], "default": c["variant"] is None,
            "tests": suite_tests[c["suite"]], "builds": set(), "labels": set(),
            "searches": set()})
        e["builds"].add(c["build"])
        e["labels"].update(c.get("labels") or [])
        # `test-<platform>/<build>-[geckoview-]<suite>`: a Treeherder search
        # for it lists the suite's jobs with every variant suffix.
        for lb in c.get("labels") or []:
            i = lb.find(c["suite"])
            if i > 0:
                e["searches"].add(lb[:i + len(c["suite"])])
    order = sorted(suite_tests, key=lambda su: -suite_tests[su])
    return {p: sorted(({**e, "builds": sorted(e["builds"]), "labels": sorted(e["labels"]),
                        "searches": sorted(e["searches"])} for e in v.values()),
                      key=lambda e: (order.index(e["suite"]), not e["default"], e["variant"] or ""))
            for p, v in out.items()}


TASK_KINDS = {"mochitest-media": "taskcluster/kinds/mochitest/kind.yml",
              "mochitest-browser-media": "taskcluster/kinds/mochitest/kind.yml",
              "web-platform-tests-eme": "taskcluster/kinds/web-platform-tests/kind.yml",
              "web-platform-tests-webcodecs": "taskcluster/kinds/web-platform-tests/kind.yml"}


def task_defs(texts: dict[str, str]) -> dict[str, dict]:
    """{task: {path, line}}: where each media task is defined in its kind file."""
    out = {}
    for task, path in TASK_KINDS.items():
        for n, line in enumerate((texts.get(path) or "").splitlines(), 1):
            if re.match(rf"^\s*{re.escape(task)}:\s*$", line):
                out[task] = {"path": path, "line": n}
                break
    return out


def rule_line(text: str, entry: str, needle: str) -> int | None:
    """Line number of the first `needle` after the `entry:` key in a YAML file."""
    inside = False
    for n, line in enumerate(text.splitlines(), 1):
        if re.match(rf"^\s*{re.escape(entry)}:\s*$", line):
            inside = True
        elif inside and needle in line:
            return n
    return None


def disabled_blocks(listed: list[dict], min_size: int = 3, cap: int = 8) -> list[dict]:
    """The largest groups of tests disabled by one condition in one manifest.

    One blanket skip often explains most of a platform's loss, and it is
    one edit to undo; per-test rows hide that.
    """
    groups: dict[tuple, dict] = {}
    for t in listed:
        off = tuple(p for p in PLATFORMS if t["states"].get(p) == "disabled")
        # WPT rows carry no shared condition: each file has its own metadata.
        if not off or not t.get("skip_if"):
            continue
        key = (t["manifest"], tuple(t.get("skip_if") or ()), off)
        g = groups.setdefault(key, {"manifest": t["manifest"], "kind": t["kind"],
                                    "skip_if": list(key[1]), "platforms": list(off),
                                    "bugs": set(), "tests": 0})
        g["tests"] += 1
        g["bugs"].update(t.get("bugs") or [])
    big = sorted((g for g in groups.values() if g["tests"] >= min_size),
                 key=lambda g: -g["tests"])[:cap]
    return [{**g, "bugs": sorted(g["bugs"])} for g in big]


def gecko_point(date: str, rev: str, manifest: dict, reftests: dict | None) -> dict:
    """One trend point: the Gecko-harness shares per platform on one day."""
    plats = {}
    for p in PLATFORMS:
        c = _merge(manifest["by_platform"][p], (reftests or {}).get("by_platform", {}).get(p, {}))
        plats[p] = {"share": run_share(c), "default_share": default_share(c),
                    "disabled": c["disabled"], "counted": counted_total(c)}
    return {"date": date, "rev": rev, "platforms": plats}


def tasks_point(date: str, rev: str, tasks: dict) -> dict:
    """One trend point: the normal-job run rate per platform group."""
    return {"date": date, "rev": rev, "groups": {
        g: {"rate": d["rate"], "normal": d["normal"], "applicable": d["applicable"]}
        for g, d in tasks["groups"].items()}}


def upsert_point(history: list[dict], point: dict) -> list[dict]:
    """Add or replace the point for its date; keep the list sorted by date."""
    out = [h for h in history if h["date"] != point["date"]] + [point]
    return sorted(out, key=lambda h: h["date"])


def _suite_tests(raw: dict) -> dict[str, int]:
    out = dict((raw.get("manifest") or {}).get("by_suite") or {})
    for kind, k in ((raw.get("reftests") or {}).get("by_kind") or {}).items():
        out[kind] = out.get(kind, 0) + k["tests"]
    return out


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
        "media_runs": media_runs(raw.get("configs") or []),
        "blocks": disabled_blocks(listed),
        "warnings": raw.get("warnings") or [],
        "stale": raw.get("stale"),
        "intermittents": raw.get("intermittents"),
        "interop": raw.get("interop"),
        "coverage": raw.get("coverage"),
        "history": raw.get("history") or [],
        "wpt_dirs": raw.get("wpt_dirs") or {},
        "decision_revision": raw.get("decision_revision"),
        "ci_jobs": ci_jobs(raw.get("configs") or [], _suite_tests(raw)),
        "kind_rule": raw.get("kind_rule"),
        "coverage_depth": raw.get("coverage_depth"),
        "regressions": raw.get("regressions"),
        "fuzz": raw.get("fuzz"),
        "mutation": raw.get("mutation"),
        "tasks": raw.get("tasks"),
        "task_defs": raw.get("task_defs") or {},
        "test_defs": raw.get("test_defs") or {},
        "searchfox_rev": raw.get("searchfox_rev"),
        "tasks_history": raw.get("tasks_history") or [],
    }
