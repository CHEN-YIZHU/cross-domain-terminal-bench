"""Reproduce proposed public fixes independently on ranked historical fsspec bases."""

import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
PATCHES = ROOT / "patches"
OUTPUT = ROOT / "systems-trials"
SANDBOX = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def git_apply(repo, patch, check=True):
    return subprocess.run(
        ["git", "apply", *(["--check"] if check else []), str(patch)],
        cwd=repo, capture_output=True, text=True, timeout=20,
    )


def extract(archive, work):
    subprocess.run(["tar", "xf", str(archive), "-C", str(work)], check=True)


def targets(patch):
    content = patch.read_text()
    paths = sorted(set(re.findall(r"^\+\+\+ b/(.*?test_[^/]+\.py)$", content, re.MULTILINE)))
    names = sorted(set(re.findall(r"^(?:\+|@@ [^@]+@@).*?def (test_\w+)", content, re.MULTILINE)))
    return paths, names


def changed_test_functions(repo, patch, known_names):
    names = set(known_names)
    active_file = None
    new_line = 0
    additions = {}
    for line in patch.read_text().splitlines():
        if line.startswith("+++ b/"):
            active_file = line[6:]
        elif line.startswith("@@"):
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", line)
            if match:
                new_line = int(match.group(1))
        elif line.startswith("+") and active_file:
            additions.setdefault(active_file, set()).add(new_line)
            new_line += 1
        elif line.startswith(" "):
            new_line += 1
    for filename, positions in additions.items():
        if not Path(filename).name.startswith("test_") or not filename.endswith(".py"):
            continue
        source = repo / filename
        for fn in ast.walk(ast.parse(source.read_text())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
                continue
            start = min([fn.lineno, *(d.lineno for d in fn.decorator_list)])
            if any(start <= line <= fn.end_lineno for line in positions):
                names.add(fn.name)
    return sorted(names)


def pytest_run(repo, evidence, label, paths, names=()):
    report = evidence / f"{label}.xml"
    command = [*SANDBOX, sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               "--junitxml", str(report), *paths]
    if names:
        command += ["-k", " or ".join(names)]
    env = {**os.environ, "PYTHONPATH": str(repo), "PYTHONDONTWRITEBYTECODE": "1"}
    start = time.monotonic()
    with (evidence / f"{label}.log").open("w") as log:
        try:
            rc = subprocess.run(command, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT,
                                timeout=85).returncode
        except subprocess.TimeoutExpired:
            rc = 124
    actual = {}
    if report.exists():
        for case in ET.parse(report).iter("testcase"):
            node = case.get("classname") + "::" + case.get("name")
            tags = {d.tag for d in case}
            actual[node] = next((s for s in ("failure", "error", "skipped") if s in tags), "passed")
    return {"exit": rc, "seconds": round(time.monotonic() - start, 2), "results": actual}


def replay(archive, directory, pr):
    out = directory / str(pr)
    out.mkdir(exist_ok=True)
    gold = PATCHES / f"{pr}.gold.diff"
    test = PATCHES / f"{pr}.test.diff"
    paths, names = targets(test)
    receipt = {"pr": pr, "test_files": paths, "names": names}
    with tempfile.TemporaryDirectory(dir=directory) as td:
        work = Path(td)
        extract(archive, work)
        checks = {kind: git_apply(work, patch) for kind, patch in (("gold", gold), ("test", test))}
        failures = {k: v.stderr for k, v in checks.items() if v.returncode}
        if failures:
            receipt.update(status="patch_conflict", conflicts=failures)
        elif not paths:
            receipt.update(status="no_pytest_files")
        else:
            assert git_apply(work, test, False).returncode == 0
            names = changed_test_functions(work, test, names)
            receipt["names"] = names
            before = pytest_run(work, out, "buggy", paths, names)
            assert git_apply(work, gold, False).returncode == 0
            after = pytest_run(work, out, "gold", paths, names)
            b, a = before["results"], after["results"]
            f2p = sorted(n for n, state in b.items() if state == "failure" and a.get(n) == "passed")
            p2p_lost = sorted(n for n, state in b.items() if state == "passed" and a.get(n) != "passed")
            receipt.update(buggy=before, fixed=after, f2p=f2p, targeted_p2p_lost=p2p_lost)
            if before["exit"] not in (0, 1) or after["exit"] not in (0, 1):
                receipt["status"] = "unmeasurable"
            elif f2p and not p2p_lost and after["exit"] == 0:
                receipt["status"] = "reproduced"
            else:
                receipt["status"] = "needs_review" if f2p or p2p_lost else "no_f2p"
    save(out / "receipt.json", receipt)
    return receipt


def prepare(sha):
    directory = OUTPUT / sha[:12]
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / "source.tar"
    if not archive.exists():
        with archive.open("wb") as dest:
            subprocess.run(["git", "--git-dir", str(ROOT / "repo.git"), "archive", sha],
                           stdout=dest, check=True)
    return directory, archive


def scan(index):
    scanned = json.loads((ROOT / "systems-phase-b.json").read_text())
    base = scanned["base_candidates"][index]
    directory, archive = prepare(base["sha"])
    prs = [c["pr"] for c in scanned["candidates"] if c.get("szz")
           and c["szz"]["introduced_time"] <= base["time"] < c["szz"]["fixed_time"]]
    with ThreadPoolExecutor(max_workers=6) as pool:
        values = list(pool.map(lambda pr: replay(archive, directory, pr), prs))
    save(directory / "summary.json", {"base": base, "results": values})
    print(base["sha"], [(r["pr"], r["status"], len(r.get("f2p", []))) for r in values], flush=True)


if __name__ == "__main__":
    scan(int(sys.argv[1]))
