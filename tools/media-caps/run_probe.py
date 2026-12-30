#!/usr/bin/env python3
"""Drive the published probe page in every browser present, one JSON per target.

    .venv/bin/python tools/media-caps/run_probe.py

Why this exists: the container/codec matrix on the dashboard was written by
reading Firefox and Chromium source. That tells you what the code says, not what
a shipping browser answers, and it cannot cover WebKit without reading a third
codebase. Asking the browsers directly is more accurate and re-runnable.

Python rather than Node so it uses the repo's existing venv instead of adding a
node_modules tree to a Python project. The browser binaries are shared with any
Node install via ~/Library/Caches/ms-playwright.

**Caveat that must travel with the results:** Playwright's `webkit` is a WebKit
build, not Safari. It lacks platform codec integration that Safari gets from the
OS, so a "no" there is weaker evidence than a "no" from Chrome or Firefox.
Recorded per target as `is_proxy_for_safari` and surfaced on the page.
"""

import argparse
import json
import os
import platform
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE = (HERE.parents[1] / "media-capabilities" / "index.html").as_uri()
OUT = HERE / "results"

# Real Chrome, not Playwright's Chromium. Chromium ships without the proprietary
# codecs -- no H.264, AAC or HEVC -- so probing it would report a Chrome that does
# not exist. That makes the binary a hard requirement rather than a nicety, and it
# has to be found on whatever OS this runs on: the path was macOS-only, so on a
# Linux CI runner the target was silently skipped and the matrix quietly became
# two browsers wide.
CHROME_CANDIDATES = {
    "Darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
    ],
    "Linux": [
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome",
        "/opt/google/chrome/chrome",
    ],
    "Windows": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
}


def find_binary(env: str, candidates: dict) -> str | None:
    """A browser binary for this OS, or None. `env` names an override variable."""
    override = os.environ.get(env)
    if override:
        return override if Path(override).exists() else None
    for cand in candidates.get(platform.system(), []):
        if Path(cand).exists():
            return cand
    return None


def find_chrome() -> str | None:
    """Real Chrome's path, or None. `CHROME_PATH` overrides the search."""
    return find_binary("CHROME_PATH", CHROME_CANDIDATES)


def platform_summary() -> dict:
    """Recorded with every result: the answers are platform-specific.

    HEVC decoding on macOS comes from VideoToolbox, and a Linux Chrome build may
    ship without H.264 at all, so a matrix assembled from two operating systems is
    not a matrix. Nothing recorded this before, which made that undetectable.
    """
    return {"system": platform.system(), "release": platform.release(),
            "machine": platform.machine()}

# Firefox is driven with Selenium and geckodriver, not Playwright. Playwright
# launches Firefox with `-juggler-pipe`, which only its own patched Gecko
# understands, so it cannot drive a stock binary. Its patched build is neither
# Release nor Nightly, and Nightly-only features (for example MSE audio/mpeg,
# bug 1169485) are off in it. Selenium drives the real builds.
FIREFOX_CANDIDATES = {
    "release": {
        "Darwin": ["/Applications/Firefox.app/Contents/MacOS/firefox"],
        "Linux": ["/usr/bin/firefox"],
        "Windows": [r"C:\Program Files\Mozilla Firefox\firefox.exe"],
    },
    "nightly": {
        "Darwin": ["/Applications/Firefox Nightly.app/Contents/MacOS/firefox"],
        "Linux": ["/usr/bin/firefox-nightly"],
        "Windows": [r"C:\Program Files\Firefox Nightly\firefox.exe"],
    },
}


def find_firefox(channel: str) -> str | None:
    """A Firefox binary for `channel`, or None. `FIREFOX_<CHANNEL>_PATH` overrides."""
    return find_binary(f"FIREFOX_{channel.upper()}_PATH",
                       FIREFOX_CANDIDATES[channel])


TARGETS = [
    {"name": "firefox", "label": "Firefox", "driver": "selenium",
     "path": None, "channel": "Release",
     "resolve": lambda: find_firefox("release"), "required": True},
    # A variant of "firefox": no column on the page, it only marks the cells
    # where Nightly answers differently from Release.
    {"name": "firefox-nightly", "label": "Firefox Nightly", "driver": "selenium",
     "path": None, "channel": "Nightly",
     "resolve": lambda: find_firefox("nightly"), "required": True,
     "variant_of": "firefox"},
    {"name": "chrome", "label": "Chrome", "engine": "chromium",
     "path": None, "resolve": find_chrome, "required": True,
     "args": ["--no-first-run", "--no-default-browser-check"]},
    {"name": "webkit", "label": "WebKit (Playwright build, not Safari)",
     "engine": "webkit", "path": None, "args": [], "proxy_for_safari": True},
]

READY_JS = "typeof window.__MEDIA_CAPS__ !== 'undefined'"
LOAD_TIMEOUT_S = 60
PROBE_TIMEOUT_S = 180


def result_record(target: dict, version: str, errors: list, data: dict) -> dict:
    """One target's JSON: what was run, where, and the page's answers."""
    return {
        "target": target["name"],
        "label": target["label"],
        "browser_version": version,
        "is_proxy_for_safari": bool(target.get("proxy_for_safari")),
        "executable_path": target.get("path"),
        "channel": target.get("channel"),
        "variant_of": target.get("variant_of"),
        "platform": platform_summary(),
        "console_errors": errors,
        **(data or {}),
    }


def probe_selenium(target: dict) -> dict:
    """Probe a stock Firefox build through geckodriver (Selenium Manager)."""
    from selenium import webdriver
    from selenium.webdriver.support.ui import WebDriverWait

    opts = webdriver.FirefoxOptions()
    opts.binary_location = target["path"]
    opts.add_argument("-headless")
    driver = webdriver.Firefox(options=opts)
    try:
        driver.set_page_load_timeout(LOAD_TIMEOUT_S)
        driver.get(PAGE)
        WebDriverWait(driver, PROBE_TIMEOUT_S, poll_frequency=0.5).until(
            lambda d: d.execute_script("return " + READY_JS))
        data = driver.execute_script("return window.__MEDIA_CAPS__")
        # geckodriver exposes no console log, so errors are not collected here.
        return result_record(target, driver.capabilities.get("browserVersion", ""),
                             [], data)
    finally:
        driver.quit()


def probe_one(pw, target: dict) -> dict:
    if target.get("driver") == "selenium":
        return probe_selenium(target)
    engine = getattr(pw, target["engine"])
    kwargs = {"headless": True, "args": target["args"]}
    if target["path"]:
        kwargs["executable_path"] = target["path"]

    browser = engine.launch(**kwargs)
    try:
        page = browser.new_context().new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text)
                if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(PAGE, wait_until="domcontentloaded",
                  timeout=LOAD_TIMEOUT_S * 1000)
        # The page assigns __MEDIA_CAPS__ once every async probe has resolved.
        page.wait_for_function("() => " + READY_JS,
                               timeout=PROBE_TIMEOUT_S * 1000)
        data = page.evaluate("() => window.__MEDIA_CAPS__")
        return result_record(target, browser.version, errors, data)
    finally:
        browser.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--own-build", action="store_true",
                    help="Also probe ~/firefox/obj-*/dist/bin/firefox (debug).")
    ap.add_argument("--only", help="Probe a single target by name.")
    args = ap.parse_args(argv)

    from playwright.sync_api import sync_playwright

    targets = list(TARGETS)
    if args.own_build:
        found = sorted(Path.home().glob("firefox/obj-*/dist/bin/firefox"))
        if found:
            targets.insert(0, {"name": "firefox-own", "label": "Firefox own build",
                               "driver": "selenium", "path": str(found[0]),
                               "channel": "own build"})
    if args.only:
        targets = [t for t in targets if t["name"] == args.only]

    # Resolve binaries that are looked up rather than fixed.
    for t in targets:
        if t.get("resolve") and not t["path"]:
            t["path"] = t["resolve"]()

    OUT.mkdir(parents=True, exist_ok=True)
    summary = []
    with sync_playwright() as pw:
        for t in targets:
            if t.get("required") and not t["path"]:
                # Not a skip. A missing required browser leaves the PREVIOUS
                # run's JSON on disk, and the payload would then mix a fresh
                # date with stale answers.
                print(f"ERROR {t['label']} — not found on "
                      f"{platform.system()}; set its *_PATH variable")
                summary.append({"target": t["name"], "label": t["label"],
                                "error": "browser not found"})
                continue
            if t["path"] and not Path(t["path"]).exists():
                print(f"SKIP  {t['label']} — not installed")
                continue
            print(f"RUN   {t['label']} ...", flush=True)
            try:
                r = probe_one(pw, t)
                (OUT / f"{t['name']}.json").write_text(
                    json.dumps(r, indent=2), encoding="utf-8")
                combos = r.get("combos") or []
                playable = [c for c in combos
                            if c.get("canPlayType") in ("probably", "maybe")]
                apis = r.get("apis") or {}
                print(f"      ok — {len(combos)} combos, {len(playable)} playable, "
                      f"WebCodecs {'present' if apis.get('VideoDecoder') else 'absent'}")
                summary.append({"target": t["name"], "label": t["label"],
                                "version": r.get("browser_version"),
                                "combos": len(combos), "playable": len(playable),
                                "webcodecs": bool(apis.get("VideoDecoder"))})
            except Exception as e:  # a missing browser download is the usual case
                msg = str(e).split("\n")[0]
                print(f"      FAILED — {msg}")
                if "Executable doesn't exist" in msg and t.get("engine"):
                    print(f"      fix: .venv/bin/playwright install {t['engine']}")
                summary.append({"target": t["name"], "label": t["label"],
                                "error": msg})

    (OUT / "summary.json").write_text(
        json.dumps({"summary": summary, "platform": platform_summary()},
                   indent=2), encoding="utf-8")
    print(f"\nWrote {OUT}/")

    # Every requested target must have answered. The old rule -- succeed if ANY
    # did -- meant a run that lost Chrome exited 0, so CI would have committed a
    # two-browser matrix with a fresh date on it.
    failed = [s for s in summary if "error" in s]
    missing = [t["name"] for t in targets
               if not any(s["target"] == t["name"] and "error" not in s
                          for s in summary)]
    if failed or missing:
        print(f"\nFAILED — {len(failed)} error(s); "
              f"no fresh result for: {', '.join(missing) or 'none'}",
              file=sys.stderr)
        print("Results on disk may now mix this run with an older one; "
              "build_matrix.py will say so.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
