#!/usr/bin/env python3
"""Turn mutation_pilot.py results into playback/data_mutation.json.

Whether gtest reaches a function comes from the relman `all:gtest`
coverage: the function is found by name in the file at the coverage
revision, and it is reached if any line of its body ran.

Usage:
  tools/mutation_summary.py --results results.jsonl --scope <dir> \\
      --coverage-rev <hg rev> --out playback/data_mutation.json
"""

import argparse
import json
import subprocess
import sys
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mutation_pilot import functions  # noqa: E402
from reviewstats.testhealth import summarize_mutation  # noqa: E402

RAW = "https://raw.githubusercontent.com/mozilla-firefox/firefox/{rev}/{path}"
COV = "https://storage.googleapis.com/relman-code-coverage-prod/mozilla-central/{rev}/all:gtest.json.zstd"
HG2GIT = "https://lando.moz.tools/api/hg2git/firefox/{rev}"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "firefox-review-stats"})
    return urllib.request.urlopen(req, timeout=300).read()


def file_coverage(tree, path):
    node = tree
    for part in path.split("/"):
        node = (node.get("children") or {}).get(part)
        if node is None:
            return None
    return node.get("coverage")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--coverage-rev", required=True)
    ap.add_argument("--tree-rev", required=True, help="Firefox git revision the mutants used.")
    ap.add_argument("--filter-suites", type=int, help="How many gtest suites ran.")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    records = [json.loads(line) for line in a.results.read_text().splitlines() if line]
    git_rev = json.loads(_get(HG2GIT.format(rev=a.coverage_rev)))["git_hash"]
    tree = json.loads(subprocess.run(["zstd", "-dqc"], input=_get(COV.format(rev=a.coverage_rev)),
                                     capture_output=True, check=True).stdout)
    reached = {}
    for path in sorted({r["path"] for r in records}):
        cov = file_coverage(tree, path)
        text = _get(RAW.format(rev=git_rev, path=path)).decode()
        spans = {}
        for fn in functions(text):
            spans.setdefault(fn["name"], []).append(fn["body"])
        for name in {r["function"] for r in records if r["path"] == path}:
            if cov is None or name not in spans:
                reached[(path, name)] = None
                continue
            reached[(path, name)] = any(
                (cov[i] if i < len(cov) else -1) > 0
                for b0, b1 in spans[name] for i in range(b0, b1))
    out = summarize_mutation(records, reached, a.scope)
    out.update({"date": date.today().isoformat(), "tree_rev": a.tree_rev,
                "coverage_rev": a.coverage_rev, "gtest_suites": a.filter_suites,
                "seconds": sum(r.get("seconds", 0) for r in records)})
    a.out.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
