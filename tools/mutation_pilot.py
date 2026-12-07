#!/usr/bin/env python3
"""Extreme-mutation pilot: empty each function and see if a gtest fails.

For every top-level function definition in the given files, replace the
body with `return <default>;` (bool: both `false` and `true`; void: an
empty body), rebuild, run the gtest filter, and restore the file. A
mutant no test catches is a function the tests run but do not check
("pseudo-tested", Niedermayr et al. 2016).

Usage:
  tools/mutation_pilot.py --tree ~/firefox-mutation --filter "$(cat filter.txt)" \\
      --out results.jsonl dom/media/.../H264.cpp ...

Results are appended one JSON line per mutant, so a stopped run resumes.
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

_SIG_START = re.compile(r"^[A-Za-z_/\[][^;{}]*$|^[A-Za-z_/\[][^;]*\{$")
_SKIP = re.compile(r"^\s*(namespace|class|struct|union|enum|template|static const|const |#|//|extern)\b")
_NAME = re.compile(r"([~\w:]+)\s*\($")


def functions(text: str) -> list[dict]:
    """Top-level function definitions, Mozilla style: signature at column 0,
    `{` ending the signature, `}` at column 0 closing the body."""
    lines = text.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = re.sub(r"^/\*.*?\*/\s*", "", lines[i])
        if not line[:1].isalpha() or _SKIP.match(line) or line.rstrip().endswith(";"):
            i += 1
            continue
        j = i
        while j < len(lines) and not lines[j].rstrip().endswith("{") and j - i < 6:
            if lines[j].rstrip().endswith(";"):
                break
            j += 1
        if j >= len(lines) or not lines[j].rstrip().endswith("{"):
            i += 1
            continue
        sig = " ".join([line.strip()] + [l.strip() for l in lines[i + 1:j + 1]])[:-1].strip()
        k = j + 1
        while k < len(lines) and not lines[k].startswith("}"):
            k += 1
        if "(" not in sig or "=" in sig.split("(")[0] or k >= len(lines):
            i = k + 1
            continue
        m = _NAME.search(sig.split("(")[0] + "(")
        name = m.group(1) if m else ""
        ret = sig[:m.start()].strip() if m else ""
        ret = re.sub(r"\b(static|inline|constexpr|MOZ_\w+|/\*.*?\*/)\s*", "", ret).strip()
        short = name.split("::")[-1]
        ctor = "::" in name and (short == name.split("::")[-2] or short.startswith("~"))
        if name and ret and not ctor and "operator" not in name and k > j + 1:
            out.append({"name": name, "ret": ret, "sig_line": i + 1,
                        "body": (j + 1, k)})  # body lines [j+1, k) 0-based
        i = k + 1
    return out


def _template_args(text: str) -> list[str]:
    inner = text[text.index("<") + 1:text.rindex(">")]
    out, depth, cur = [], 0, ""
    for ch in inner:
        depth += ch == "<"
        depth -= ch == ">"
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return out + [cur.strip()]


def mutants(fn: dict) -> list[tuple[str, str]]:
    """Descartes-style extreme mutants: one per plausible default value."""
    ret = fn["ret"]
    if ret == "void":
        return [("empty", "")]
    if ret == "bool":
        return [("return false", "  return false;"), ("return true", "  return true;")]
    if re.match(r"^(mozilla::)?Result<", ret):
        ok = _template_args(ret)[0]
        ok_body = "  return Ok();" if ok in ("Ok", "mozilla::Ok") else f"  return {ok}{{}};"
        return [("return Err", "  return Err(NS_ERROR_FAILURE);"), ("return Ok", ok_body)]
    return [("return {}", "  return {};")]


MUTANT_TIMEOUT = 900


def run(cmd, cwd, log):
    """Exit code, or None when the run passed MUTANT_TIMEOUT seconds."""
    with open(log, "w") as f:
        try:
            return subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                                  timeout=MUTANT_TIMEOUT).returncode
        except subprocess.TimeoutExpired:
            return None


def classify(rc, text: str) -> str:
    if "TEST_START" not in text:
        return "invalid"  # did not build
    if rc is None:
        return "timeout"  # a hang is a detected change
    return "survived" if rc == 0 else "killed"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", type=Path, required=True)
    ap.add_argument("--filter", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--list", action="store_true", help="Only list the mutants.")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    done = set()
    if a.out.exists():
        done = {(r["path"], r["line"], r["mutant"])
                for r in map(json.loads, a.out.read_text().splitlines())}
    logs = a.tree / "artifacts" / "mutation"
    logs.mkdir(parents=True, exist_ok=True)
    if not a.list:
        rc = run(["./mach", "gtest", a.filter], a.tree, logs / "baseline.log")
        if rc != 0:
            print(f"baseline gtest run failed (exit {rc}); see {logs / 'baseline.log'}",
                  file=sys.stderr)
            return 1
    for path in a.files:
        src = a.tree / path
        orig = src.read_text()
        for fn in functions(orig):
            for label, body in mutants(fn):
                key = (path, fn["sig_line"], label)
                if a.list:
                    print(path, fn["sig_line"], fn["name"], label)
                    continue
                if key in done:
                    continue
                lines = orig.split("\n")
                b0, b1 = fn["body"]
                src.write_text("\n".join(lines[:b0] + ([body] if body else []) + lines[b1:]))
                t0 = time.time()
                tag = f"{Path(path).stem}-{fn['sig_line']}-{label.replace(' ', '_').replace('{}', 'default')}"
                try:
                    # `mach gtest` builds the gtest libxul before running.
                    rc = run(["./mach", "gtest", a.filter], a.tree, logs / f"{tag}.log")
                    result = classify(rc, (logs / f"{tag}.log").read_text(errors="replace"))
                    if result == "survived":
                        # A survivor must survive twice: rules out a flaky pass.
                        rc = run(["./mach", "gtest", a.filter], a.tree, logs / f"{tag}-rerun.log")
                        if classify(rc, (logs / f"{tag}-rerun.log").read_text(errors="replace")) != "survived":
                            result = "flaky"
                finally:
                    src.write_text(orig)
                rec = {"path": path, "function": fn["name"], "line": fn["sig_line"],
                       "mutant": label, "result": result, "seconds": round(time.time() - t0)}
                with a.out.open("a") as f:
                    f.write(json.dumps(rec) + "\n")
                print(json.dumps(rec), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
