"""Test health per platform — the Tests subview of Media Health.

Answers: **how much of the playback test suite actually runs on each platform,
and which skips have outlived their reason?** A test disabled "for now" is the
cheapest way to make CI green and the easiest thing to forget, so the view puts
the disabled share and the skips citing an already-fixed bug side by side.

Four decisions shape it.

**A test is disabled on a platform only when every configuration of it skips.**
Conditions are evaluated per configuration (OS version × arch × debug/opt), so
"skipped on macOS 10.15 debug" reads as partial, not as macOS losing the test.
Variant-only skips (`wmfme`, `mda_gpu`) do not count: the default variant runs.

**The score is one share, not a weighted blend.** Running tests over all tests,
pooling manifest tests (mochitest, browser-chrome, xpcshell, chrome) with media
WPT files. A composite of unlike signals hides which one moved; flakiness and
cross-browser results sit next to it instead of inside it.

**Conditions are parsed, never `eval`ed.** Manifest and WPT conditions share a
small grammar (`== != && || ! and or not ( )`), and an unknown identifier is
false, the way manifestparser treats it. Anything else raises and is reported.

**A skip is a re-enable candidate when its cited bug is RESOLVED FIXED.** That
is evidence, not proof: a fix can be partial. Bugs closed any other way are
counted separately, as are skips that cite no bug at all.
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
      (?P<str>'[^']*'|"[^"]*")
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
        if m.group("str") is not None:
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


# ---------------------------------------------------------------- platforms

_BASE_ENV = dict(verify=False, wmfme=False, mda_gpu=False, xorigin=False,
                 standalone=False, crashreporter=True, macos_vm=False,
                 macosVm=False, appname="firefox", is_emulator=False,
                 fission=True, headless=False, ccov=False, asan=False,
                 tsan=False, bits=64)

# The configurations CI runs for each platform, as of 2026-12. Kept small on
# purpose: a configuration listed here and not run by CI would make a skip on
# it look like coverage lost.
_PLATFORM_CONFIGS = {
    "linux": [dict(os="linux", os_version="24.04", arch="x86_64",
                   processor="x86_64", display=d) for d in ("x11", "wayland")],
    "win": [dict(os="win", os_version=v, arch=a, processor=a)
            for v, a in (("11.26100", "x86_64"), ("11.26200", "x86_64"),
                         ("11.26100", "aarch64"))],
    "mac": [dict(os="mac", os_version=v, arch=a, processor=a)
            for v, a in (("15.30", "aarch64"), ("10.15", "x86_64"))],
    "android": [dict(os="android", os_version="14", arch="x86_64",
                     processor="x86_64", is_emulator=True, fission=False)],
}


def platform_envs() -> dict[str, list[dict]]:
    return {
        p: [dict(_BASE_ENV, **cfg, debug=debug, opt=not debug)
            for cfg in cfgs for debug in (False, True)]
        for p, cfgs in _PLATFORM_CONFIGS.items()
    }


def _conds(text) -> list[str]:
    return [c.strip() for c in (text or "").splitlines() if c.strip()]


def _skipped(test: dict, env: dict) -> bool:
    run_if = _conds(test.get("run-if"))
    if run_if and not any(eval_condition(c, env) for c in run_if):
        return True
    return any(eval_condition(c, env) for c in _conds(test.get("skip-if")))


def manifest_status(test: dict, envs: list[dict]) -> str:
    """`disabled` (every config skips), `partial` (some do) or `running`."""
    skips = [_skipped(test, e) for e in envs]
    if all(skips):
        return "disabled"
    return "partial" if any(skips) else "running"


# Suites CI never schedules on a platform. Their tests are out of that
# platform's total instead of counting as running there.
NOT_SCHEDULED = {"android": ("browser", "chrome", "a11y")}


def _suite(manifest: str) -> str:
    name = manifest.rsplit("/", 1)[-1].removesuffix(".toml")
    for suite in ("browser", "xpcshell", "chrome", "a11y"):
        if name.startswith(suite):
            return suite
    return "mochitest"


def summarize_manifest_tests(tests: list[dict]) -> dict:
    """Per-platform disabled counts for in-scope TOML-manifest tests.

    `tests` are entries of the `test-info-all-tests.json` artifact. Reftest
    lists, crashtests and perftests are left out: the artifact keeps no
    reftest conditions, and perftests do not run as CI tests.
    """
    envs = platform_envs()
    by_platform = {p: {"disabled": 0, "partial": 0, "running": 0, "total": 0,
                       "not_scheduled": 0} for p in PLATFORMS}
    by_suite: dict[str, int] = {}
    suite_disabled: dict[str, dict[str, int]] = {}
    disabled, unparsed, total = [], [], 0
    for t in tests:
        manifest = (t.get("manifest") or [""])[0]
        if not (in_playback_scope(t.get("test", "")) and manifest.endswith(".toml")
                and not manifest.endswith("perftest.toml")):
            continue
        total += 1
        suite = _suite(manifest)
        by_suite[suite] = by_suite.get(suite, 0) + 1
        per_suite = suite_disabled.setdefault(suite, {p: 0 for p in PLATFORMS})
        off = []
        for p in PLATFORMS:
            if suite in NOT_SCHEDULED.get(p, ()):
                by_platform[p]["not_scheduled"] += 1
                continue
            by_platform[p]["total"] += 1
            try:
                st = manifest_status(t, envs[p])
            except ValueError:
                for c in _conds(t.get("skip-if")) + _conds(t.get("run-if")):
                    if c not in unparsed:
                        unparsed.append(c)
                st = "running"
            by_platform[p][st] += 1
            if st == "disabled":
                off.append(p)
                per_suite[p] += 1
        if off:
            disabled.append({"test": t["test"], "manifest": manifest,
                             "platforms": off})
    return {"total": total, "by_platform": by_platform,
            "by_suite": dict(sorted(by_suite.items())),
            "suite_disabled": dict(sorted(suite_disabled.items())),
            "disabled": disabled, "unparsed": unparsed}


# ---------------------------------------------------------------- WPT

def _wpt_envs(platform: str) -> list[dict]:
    return [dict(e, os_version="") for e in platform_envs()[platform]]


def _entry_matches(entries, envs) -> bool:
    for e in entries or []:
        if not (isinstance(e, list) and e):
            continue
        cond = e[0]
        if cond is None:
            return True
        try:
            if any(eval_condition(cond, env) for env in envs):
                return True
        except ValueError:
            continue
    return False


def _entry_reason(entries) -> str:
    return " ".join(str(e[1]) for e in entries or []
                    if isinstance(e, list) and len(e) > 1)


_BUG_RE = re.compile(r"(?:[Bb]ug\s*#?\s*|show_bug\.cgi\?id=|bugzil\.la/)(\d{5,8})")
_SHORT_BUG_RE = re.compile(r"\b[Bb]ug\s+(\d+)\b")


def summarize_wpt_metadata(summary: dict, totals: dict[str, int]) -> dict:
    """Per-platform disabled / intermittent file counts for media WPT dirs.

    `summary` is `source-wpt-metadata-summary`'s `summary.json`; `totals` maps
    each directory to its number of test files. Counted per file (`_filename`)
    to match `totals`: a file is disabled when every variant of it (window,
    worker, `?query` subvariants) is, and intermittent when any variant is.
    A directory's `disabled` (from `__dir__.ini`) covers its subdirectories.
    """
    envs = {p: _wpt_envs(p) for p in PLATFORMS}
    dir_off_cache: dict[str, set] = {}

    def dir_off(key: str) -> set:
        if key not in dir_off_cache:
            parent = key.rsplit("/", 1)[0] if "/" in key else None
            own = {p for p in PLATFORMS
                   if _entry_matches((summary.get(key) or {}).get("disabled"), envs[p])}
            dir_off_cache[key] = own | (dir_off(parent) if parent else set())
        return dir_off_cache[key]

    out = {}
    for d, n in totals.items():
        variants: dict[str, list[dict]] = {}
        for key, node in summary.items():
            if key == d or key.startswith(d + "/"):
                for t in (node.get("_tests") or {}).values():
                    variants.setdefault(f"{key}/{t.get('_filename', '')}", []).append(
                        (key, t))
        counts = {p: {"disabled": 0, "intermittent": 0} for p in PLATFORMS}
        reasons = []
        for fname, vs in sorted(variants.items()):
            off = []
            for p in PLATFORMS:
                if all(p in dir_off(key) or _entry_matches(t.get("disabled"), envs[p])
                       for key, t in vs):
                    counts[p]["disabled"] += 1
                    off.append(p)
                if any(_entry_matches(t.get("intermittent"), envs[p]) for _, t in vs):
                    counts[p]["intermittent"] += 1
            if off:
                text = " ".join(_entry_reason(t.get("disabled")) or
                                _entry_reason((summary.get(key) or {}).get("disabled"))
                                for key, t in vs)
                bugs = _BUG_RE.findall(text) or _SHORT_BUG_RE.findall(text)
                reasons.append({"test": fname, "platforms": off,
                                "bugs": sorted(set(bugs))})
        out[d] = {"tests": n, "by_platform": counts, "disabled": reasons}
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


def stale_skips(annotations: list[dict], bugs: dict[str, dict], now: datetime) -> dict:
    """Which skips cite a closed bug, and how old the cited bugs are.

    `bugs` maps bug id (str) to a Bugzilla REST record with `status`,
    `resolution`, `creation_time`, `last_change_time` and `summary`.
    """
    cite = [a for a in annotations if a["bugs"]]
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
                "file": a["file"], "line": a["line"], "section": a["section"],
                "cond": a["cond"], "bug": fixed["id"], "summary": fixed["summary"],
                "closed_days": (now - _parse_ts(fixed["last_change_time"])).days,
            })
    candidates.sort(key=lambda c: -c["closed_days"])
    grouped: dict[tuple, dict] = {}
    for c in candidates:
        g = grouped.setdefault((c["kind"], c["bug"]), {
            "kind": c["kind"], "bug": c["bug"], "summary": c["summary"],
            "closed_days": c["closed_days"], "skips": []})
        g["skips"].append({k: c[k] for k in ("file", "line", "section", "cond")})
    return {
        "total": len(annotations),
        "cite_bug": len(cite),
        "no_bug": len(annotations) - len(cite),
        "cite_closed": closed,
        "candidates": candidates,
        "candidate_bugs": list(grouped.values()),
        "candidates_by_kind": {
            k: sum(c["kind"] == k for c in candidates) for k in ("manifest", "wpt")},
        "median_bug_age_days": statistics.median(ages) if ages else None,
    }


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

def build_testhealth_view(raw: dict | None) -> dict | None:
    """Shape the stored payload for the page, adding the per-platform score."""
    if not raw or not raw.get("manifest"):
        return None
    m, wpt = raw["manifest"], raw.get("wpt") or {}
    wpt_total = sum(d["tests"] for d in wpt.values())
    scorecard = []
    for p in PLATFORMS:
        mp = m["by_platform"][p]
        wpt_off = sum(d["by_platform"][p]["disabled"] for d in wpt.values())
        total = mp["total"] + wpt_total
        off = mp["disabled"] + wpt_off
        scorecard.append({
            "platform": p, "label": PLATFORM_LABELS[p],
            "running_pct": round(100 * (total - off) / total, 1) if total else None,
            "disabled": off, "total": total,
            "manifest_disabled": mp["disabled"], "manifest_partial": mp["partial"],
            "manifest_total": mp["total"],
            "not_scheduled": mp["not_scheduled"],
            "wpt_disabled": wpt_off, "wpt_total": wpt_total,
            "wpt_intermittent": sum(d["by_platform"][p]["intermittent"]
                                    for d in wpt.values()),
            "line_coverage": (((raw.get("coverage") or {}).get("platforms") or {})
                              .get(p) or {}).get("pct"),
            "intermittent_failures": ((raw.get("intermittents") or {})
                                      .get("by_platform") or {}).get(
                                          {"win": "windows"}.get(p, p)),
        })
    ranked = sorted((s for s in scorecard if s["running_pct"] is not None),
                    key=lambda s: -s["running_pct"])
    return {
        "fetched_at": raw.get("fetched_at"),
        "sources": raw.get("sources") or {},
        "scorecard": scorecard,
        "best": ranked[0]["platform"] if ranked else None,
        "worst": ranked[-1]["platform"] if ranked else None,
        "manifest": m,
        "not_scheduled": {p: list(v) for p, v in NOT_SCHEDULED.items()},
        "wpt": wpt,
        "stale": raw.get("stale"),
        "intermittents": raw.get("intermittents"),
        "interop": raw.get("interop"),
        "coverage": raw.get("coverage"),
    }
