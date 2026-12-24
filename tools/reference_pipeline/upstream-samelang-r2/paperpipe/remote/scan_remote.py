#!/usr/bin/env python3
"""Runs INSIDE a CCE session (stdlib only, Python >= 3.8).

SWE-sweep B.3/B.4 for one repository, in two phases inside the same session:

phase-a (cheap, blob-less): clone the default branch and PR head refs, list first-parent
  commits, locate merged PRs by their merge commit (second parent == refs/pull/N/head) or by
  the GitHub squash subject "(#N)", and classify each PR's changed paths (trees only).
phase-b (full objects): for PRs kept by the host, build gold fix / test patch, apply the
  pre-filters (< 100 files and < 10,000 changed lines, non-empty gold and test, identical
  gold or identical test removed), run SZZ, compute the coverage curve and pick up to 10
  base candidates near the peak (release tags first).

Usage:
  scan_remote.py phase-a <owner/name> <workdir> <out.json>
  scan_remote.py phase-b <owner/name> <workdir> <keep.json> <out.json> [--threads N]
"""
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import time

GIT_TIMEOUT = 3600

TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|testing|spec|specs|testdata|test[-_]data|fixtures?|__fixtures__|__mocks__|__snapshots__|e2e|integration[-_]tests?|unittests?)(/|$)", re.I)
TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test\.[^/]+|[^/]*_tests?\.[^/]+|[^/]*\.(test|spec|tests)\.[^/]+|[^/]*_spec\.rb|[^/]*Tests?\.(java|kt|scala|cs|swift|php|groovy)|conftest\.py|[^/]*\.phpt)$", re.I)
JAVA_TEST_ROOT = re.compile(r"(^|/)src/(test|tests|it|integrationTest|testFixtures)/", re.I)
DOC_PATH = re.compile(r"(^|/)(docs?|documentation|site|website|examples?|samples?|benchmarks?|bench|\.github|\.circleci|\.gitlab|\.vscode|\.idea|changelog(\.d)?|changes|news|release[-_]notes)(/|$)", re.I)
DOC_FILE = re.compile(r"\.(md|mdx|rst|txt|adoc|asciidoc|org|textile|pod|png|jpe?g|gif|svg|ico|webp|pdf)$|(^|/)(CHANGELOG|CHANGES|HISTORY|NEWS|AUTHORS|CONTRIBUTORS|LICEN[CS]E|NOTICE|README|CODEOWNERS)[^/]*$|(^|/)\.(travis|appveyor|gitlab-ci|pre-commit-config|readthedocs|codecov|coveragerc|editorconfig|gitattributes|gitignore|mailmap|prettierrc|eslintignore|prettierignore|markdownlint)[^/]*$|(^|/)(azure-pipelines|codecov|renovate|dependabot|mkdocs|netlify|vercel)\.[a-z]+$", re.I)
LOCKFILE = re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|Cargo\.lock|go\.sum|poetry\.lock|Pipfile\.lock|uv\.lock|pdm\.lock|composer\.lock|Gemfile\.lock|mix\.lock|packages\.lock\.json|gradle\.lockfile|pubspec\.lock|flake\.lock)$", re.I)
PR_SUBJECT = re.compile(r"^Merge pull request #(\d+)\b")
SQUASH_SUBJECT = re.compile(r"\((?:PR\s*)?#(\d+)\)\s*$", re.I)
ISSUE_REF = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:[\w.-]+/[\w.-]+)?#(\d+)", re.I)
# Same keyword set as the 2026-11 profile ("source_fix_prs"), so the threshold stays calibrated.
FIX_WORDS = re.compile(r"\b(fix(?:es|ed|ing)?|bug|regression|incorrect|crash|panic|wrong|broken)\b", re.I)
RELEASE_TAG = re.compile(r"^(v|release[-_/]?|rel[-_]?)?\d+(\.\d+){0,3}([-.]?(post|p)\d+)?$", re.I)
MANIFESTS = {"go.mod", "package.json", ".nvmrc", ".node-version", "setup.py", "setup.cfg", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
             "tox.ini", ".python-version", "Pipfile", "Cargo.toml", "rust-toolchain", "rust-toolchain.toml", "pom.xml", "build.gradle", "build.gradle.kts",
             "settings.gradle", "gradle.properties", "composer.json", "Gemfile", ".ruby-version", "CMakeLists.txt", "Makefile", "meson.build", "configure.ac",
             ".tool-versions", "global.json", "Directory.Build.props", "mix.exs", "Project.toml", "dune-project", ".travis.yml", "noxfile.py", "pytest.ini"}


def git(gitdir, *args, timeout=600, check=True):
    # No mailmap: in a blob-less clone reading .mailmap would trigger a lazy blob fetch.
    r = subprocess.run(["git", "-c", "log.mailmap=false", "--git-dir=" + gitdir, *args], capture_output=True, text=True, errors="surrogateescape", timeout=timeout)
    if check and r.returncode:
        raise RuntimeError("git %s failed rc=%s: %s" % (" ".join(args[:3]), r.returncode, (r.stderr or "")[-500:]))
    return r


def classify(path):
    if LOCKFILE.search(path):
        return "drop"
    if TEST_DIR.search(path) or TEST_FILE.search(path) or JAVA_TEST_ROOT.search(path):
        return "test"
    if DOC_PATH.search(path) or DOC_FILE.search(path):
        return "drop"
    return "source"


def write_json(path, value):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(value, f)
    os.replace(tmp, path)


def phase_a(repo, work, out_path):
    t0 = time.time()
    timings = {}
    os.makedirs(work, exist_ok=True)
    gitdir = os.path.join(work, "repo.git")
    result = {"repo": repo, "schema": "paper-scan-a-2"}
    try:
        s = time.time()
        if not os.path.isdir(gitdir):
            subprocess.run(["git", "clone", "--quiet", "--bare", "--filter=blob:none", "https://github.com/%s.git" % repo, gitdir], check=True, capture_output=True, text=True, timeout=GIT_TIMEOUT)
        timings["clone"] = round(time.time() - s, 2)
        s = time.time()
        fetched = git(gitdir, "fetch", "--quiet", "origin", "+refs/pull/*/head:refs/pr/*", timeout=GIT_TIMEOUT, check=False)
        timings["pr_fetch"] = round(time.time() - s, 2)
    except subprocess.TimeoutExpired:
        result.update(status="history_fetch_timeout", timings=timings, wall_seconds=round(time.time() - t0, 2))
        return write_json(out_path, result)
    except subprocess.CalledProcessError as error:
        result.update(status="clone_failed", error=(error.stderr or "")[-800:], timings=timings, wall_seconds=round(time.time() - t0, 2))
        return write_json(out_path, result)
    head = git(gitdir, "rev-parse", "HEAD").stdout.strip()
    pr_heads = {}
    for line in git(gitdir, "for-each-ref", "--format=%(objectname) %(refname)", "refs/pr").stdout.splitlines():
        sha, ref = line.split()
        pr_heads.setdefault(sha, int(ref.rsplit("/", 1)[1]))
    raw = git(gitdir, "log", "--first-parent", "--format=%H%x00%P%x00%ct%x00%s%x01", "HEAD", timeout=GIT_TIMEOUT).stdout
    mainline = []
    for record in raw.split("\x01"):
        parts = record.strip("\n").split("\x00")
        if len(parts) < 4:
            continue
        mainline.append({"sha": parts[0], "parents": parts[1].split(), "time": int(parts[2]), "subject": parts[3]})
    mainline.reverse()
    on_mainline = {c["sha"] for c in mainline}
    # PR identity is searched on every commit reachable from HEAD, not only the first-parent
    # chain: projects that squash fixes into an integration branch and then merge that branch
    # (dayjs: `dev` -> "D2M" merges) keep each fix's own commit off the first-parent chain.
    # One streaming pass over the full ancestry, bodies included (separate `git show` batches were
    # slow on very large blob-less clones).
    raw = git(gitdir, "log", "--format=%H%x00%P%x00%ct%x00%ae%x00%s%x00%b%x01", "HEAD", timeout=GIT_TIMEOUT).stdout
    commits = []
    authors = {}
    all_bodies = {}
    for record in raw.split("\x01"):
        parts = record.strip("\n").split("\x00")
        if len(parts) < 6:
            continue
        commits.append({"sha": parts[0], "parents": parts[1].split(), "time": int(parts[2]), "subject": parts[4]})
        authors[parts[3].lower()] = authors.get(parts[3].lower(), 0) + 1
        if parts[5]:
            all_bodies[parts[0]] = parts[5][:6000]
    del raw
    rank = {"merge_commit_pr_head": 0, "merge_commit_subject": 1, "squash_subject": 2}
    known = set(pr_heads.values())
    best = {}
    for c in commits:
        if not c["parents"]:
            continue
        pr = method = None
        if len(c["parents"]) >= 2 and c["parents"][1] in pr_heads:
            pr, method = pr_heads[c["parents"][1]], "merge_commit_pr_head"
        elif len(c["parents"]) >= 2 and PR_SUBJECT.match(c["subject"]):
            pr, method = int(PR_SUBJECT.match(c["subject"]).group(1)), "merge_commit_subject"
        elif len(c["parents"]) == 1 and SQUASH_SUBJECT.search(c["subject"]):
            pr, method = int(SQUASH_SUBJECT.search(c["subject"]).group(1)), "squash_subject"
            if known and pr not in known:
                continue
        if pr is None:
            continue
        key = (rank[method], c["sha"] not in on_mainline, c["time"])
        if pr not in best or key < best[pr][0]:
            best[pr] = (key, c, method)
    bodies = {c["sha"]: all_bodies.get(c["sha"], "") for _, c, _ in best.values()}
    del all_bodies
    prs = {}
    for pr, (_, c, method) in sorted(best.items(), key=lambda x: x[1][1]["time"]):
        title, body = c["subject"], bodies.get(c["sha"], "")
        if method.startswith("merge_commit"):
            lines = body.strip().splitlines()
            title, body = (lines[0] if lines else c["subject"]), "\n".join(lines[1:])
        prs[pr] = {"pr": pr, "commit": c["sha"], "parent": c["parents"][0], "time": c["time"], "method": method,
                   "first_parent": c["sha"] in on_mainline, "title": title[:500], "body": body[:6000]}
    s = time.time()

    def names(p):
        r = git(gitdir, "diff-tree", "-r", "--no-commit-id", "--name-only", "--no-renames", p["parent"], p["commit"], timeout=300, check=False)
        return p, r.stdout.splitlines() if r.returncode == 0 else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        listed = list(pool.map(names, prs.values()))
    timings["names"] = round(time.time() - s, 2)
    rows = []
    for p, paths in listed:
        if paths is None:
            continue
        kinds = [classify(x) for x in paths]
        text = p["title"] + "\n" + p["body"]
        rows.append({**p, "n_source": kinds.count("source"), "n_test": kinds.count("test"), "n_drop": kinds.count("drop"),
                     "fixlike": bool(FIX_WORDS.search(text)), "text_issue_refs": sorted(set(int(x) for x in ISSUE_REF.findall(text)))})
    tags = []
    for line in git(gitdir, "for-each-ref", "--format=%(refname:short)%00%(*objectname)%00%(objectname)", "refs/tags").stdout.splitlines():
        name, peeled, obj = (line.split("\x00") + ["", ""])[:3]
        tags.append({"tag": name, "sha": peeled or obj})
    result.update(status="scanned", head=head, first_parent_commits=len(mainline), reachable_commits=len(commits), pr_refs=len(pr_heads), pr_fetch_ok=fetched.returncode == 0,
                  off_first_parent_prs=sum(1 for r in rows if not r["first_parent"]),
                  history={"authors": len(authors), "authors_with_5_commits": sum(1 for n in authors.values() if n >= 5),
                           "bot_commit_share": round(sum(n for a, n in authors.items() if "bot" in a) / max(1, len(commits)), 4),
                           "first_commit_time": min((c["time"] for c in commits), default=None), "last_commit_time": max((c["time"] for c in commits), default=None)},
                  merged_prs=len(rows), test_bearing=sum(1 for r in rows if r["n_source"] and r["n_test"]),
                  fixlike_test_bearing=sum(1 for r in rows if r["n_source"] and r["n_test"] and r["fixlike"]),
                  methods={m: sum(1 for r in rows if r["method"] == m) for m in {r["method"] for r in rows}},
                  prs=rows, tags=tags, mainline=[[c["sha"], c["time"]] for c in mainline], timings=timings, wall_seconds=round(time.time() - t0, 2))
    write_json(out_path, result)


def split_patch(text):
    out = []
    for block in re.split(r"(?m)^(?=diff --git )", text):
        if not block.startswith("diff --git "):
            continue
        m = re.match(r"diff --git a/(.*?) b/(.*?)\n", block)
        if m:
            out.append((m.group(1), m.group(2), block))
    return out


def changed_lines(block):
    """Count added/removed lines by walking hunks, so content starting with --/++ is counted."""
    n = 0
    in_hunk = False
    for line in block.splitlines():
        if line.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line[:1] in ("+", "-"):
            n += 1
    return n


def fingerprint(blocks):
    keep = []
    for block in blocks:
        in_hunk = False
        for line in block.splitlines():
            if line.startswith("diff --git "):
                keep.append(line)
                in_hunk = False
            elif line.startswith("@@ "):
                in_hunk = True
            elif in_hunk and line[:1] in ("+", "-"):
                keep.append(line)
    return hashlib.sha256("\n".join(keep).encode("utf-8", "surrogateescape")).hexdigest()


def blame_targets(block):
    targets = []
    for hunk in re.split(r"(?m)^(?=@@ )", block):
        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", hunk)
        if not m:
            continue
        old = int(m.group(1))
        removed, context = [], []
        for line in hunk.splitlines()[1:]:
            if line.startswith("\\"):
                continue
            if line.startswith("-"):
                removed.append(old)
                old += 1
            elif line.startswith("+"):
                continue
            else:
                context.append(old)
                old += 1
        targets.extend(removed if removed else context)
    return sorted(set(n for n in targets if n > 0))


def ranges(numbers):
    out = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def phase_b(repo, work, keep_path, out_path, threads):
    t0 = time.time()
    timings = {}
    gitdir = os.path.join(work, "repo.git")
    keep = json.load(open(keep_path))
    prs = keep["prs"]
    s = time.time()
    # Turn the blob-less clone into a complete one: blame and diffs need every blob.
    git(gitdir, "config", "--unset-all", "remote.origin.partialclonefilter", check=False)
    git(gitdir, "config", "remote.origin.promisor", "false", check=False)
    # Only the default branch needs full objects (fix commits, their parents and release tags are
    # on its ancestry); refetching every branch made some very large repositories lose the session.
    default = (git(gitdir, "symbolic-ref", "HEAD", check=False).stdout or "").strip() or "HEAD"
    spec = f"+{default}:{default}" if default.startswith("refs/heads/") else "HEAD"
    full = git(gitdir, "fetch", "--quiet", "--refetch", "origin", spec, timeout=GIT_TIMEOUT, check=False)
    timings["refetch"] = round(time.time() - s, 2)
    if full.returncode:
        return write_json(out_path, {"repo": repo, "status": "refetch_failed", "error": full.stderr[-800:], "timings": timings})
    patch_dir = os.path.join(work, "patches")
    os.makedirs(patch_dir, exist_ok=True)
    rejected = {"no_test_change": 0, "no_source_change": 0, "size": 0, "duplicate_gold": 0, "duplicate_test": 0, "diff_failed": 0}
    seen_gold, seen_test = {}, {}
    s = time.time()

    def diff(p):
        r = git(gitdir, "diff", "--no-color", "--no-ext-diff", "--binary", "--no-renames", p["parent"], p["commit"], timeout=600, check=False)
        return p, r

    candidates = []

    def chunks():
        # Diffs are produced and consumed in bounded chunks (oldest first, so duplicate removal
        # keeps the earliest PR): holding every diff of a very large repository at once made the
        # session run out of memory.
        ordered = sorted(prs, key=lambda x: x["time"])
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
            for k in range(0, len(ordered), 64):
                for item in pool.map(diff, ordered[k:k + 64]):
                    yield item

    for p, r in chunks():
        if r.returncode:
            rejected["diff_failed"] += 1
            continue
        if len(r.stdout) > 50_000_000:
            rejected["size"] += 1
            continue
        files = split_patch(r.stdout)
        gold = [(a, b, x) for a, b, x in files if classify(b if b != "/dev/null" else a) == "source"]
        test = [(a, b, x) for a, b, x in files if classify(b if b != "/dev/null" else a) == "test"]
        if not test:
            rejected["no_test_change"] += 1
            continue
        if not gold:
            rejected["no_source_change"] += 1
            continue
        nfiles = len(gold) + len(test)
        nlines = sum(changed_lines(x) for _, _, x in gold + test)
        if nfiles >= 100 or nlines >= 10000:
            rejected["size"] += 1
            continue
        gh, th = fingerprint([x for _, _, x in gold]), fingerprint([x for _, _, x in test])
        if gh in seen_gold:
            rejected["duplicate_gold"] += 1
            continue
        if th in seen_test:
            rejected["duplicate_test"] += 1
            continue
        seen_gold[gh] = p["pr"]
        seen_test[th] = p["pr"]
        gold_text = "".join(x for _, _, x in gold)
        test_text = "".join(x for _, _, x in test)
        with open(os.path.join(patch_dir, "%d.gold.diff" % p["pr"]), "w", errors="surrogateescape") as f:
            f.write(gold_text)
        with open(os.path.join(patch_dir, "%d.test.diff" % p["pr"]), "w", errors="surrogateescape") as f:
            f.write(test_text)
        candidates.append({**p, "gold_files": [b for _, b, _ in gold], "test_files": [b for _, b, _ in test],
                           "gold_lines": sum(changed_lines(x) for _, _, x in gold), "test_lines": sum(changed_lines(x) for _, _, x in test),
                           "gold_sha256": gh, "test_sha256": th, "_gold_blocks": [(a, x) for a, _, x in gold]})
    timings["diffs"] = round(time.time() - s, 2)
    s = time.time()

    def szz(c):
        newest, blamed = None, 0
        for old_path, block in c.pop("_gold_blocks"):
            if old_path == "/dev/null" or classify(old_path) != "source" or "\nBinary files " in block or "GIT binary patch" in block:
                continue
            lines = blame_targets(block)
            if not lines:
                continue
            args = ["blame", "--line-porcelain"]
            for a, b in ranges(lines):
                args += ["-L", "%d,%d" % (a, b)]
            out = git(gitdir, *args, c["parent"], "--", old_path, timeout=900, check=False)
            if out.returncode:
                continue
            sha = None
            for line in out.stdout.splitlines():
                if re.match(r"^[0-9a-f]{40} ", line):
                    sha = line.split()[0]
                elif line.startswith("committer-time ") and sha:
                    t = int(line.split()[1])
                    blamed += 1
                    if newest is None or (t, sha) > newest:
                        newest = (t, sha)
        c["szz"] = None if newest is None else {"introduced_time": newest[0], "introduced_commit": newest[1], "fixed_time": c["time"], "blamed_lines": blamed}
        return c

    with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as pool:
        candidates = list(pool.map(szz, candidates))
    timings["szz"] = round(time.time() - s, 2)
    intervals = [c for c in candidates if c["szz"] and c["szz"]["introduced_time"] < c["szz"]["fixed_time"]]
    weights = set(keep.get("curve_prs") or [c["pr"] for c in intervals])
    curve_rows = [c for c in intervals if c["pr"] in weights]

    def count(t, rows):
        return sum(1 for c in rows if c["szz"]["introduced_time"] <= t < c["szz"]["fixed_time"])

    mainline = keep["mainline"]
    curve = [{"sha": sha, "time": t, "estimated_bugs": count(t, curve_rows)} for sha, t in mainline]
    on_mainline = {sha: t for sha, t in mainline}
    tag_rows = []
    for tag in keep.get("tags", []):
        if not RELEASE_TAG.match(tag["tag"]):
            continue
        sha = tag["sha"]
        if sha in on_mainline:
            t = on_mainline[sha]
        else:
            sha = (git(gitdir, "rev-parse", "--verify", "--quiet", sha + "^{commit}", check=False).stdout or "").strip()
            if not sha or git(gitdir, "merge-base", "--is-ancestor", sha, "HEAD", check=False, timeout=120).returncode:
                continue
            stamp = (git(gitdir, "show", "-s", "--no-show-signature", "--format=%ct", sha + "^{commit}", check=False).stdout or "").strip().splitlines()
            if not stamp or not stamp[-1].isdigit():
                continue
            t = int(stamp[-1])
        tag_rows.append({"sha": sha, "tag": tag["tag"], "time": t, "estimated_bugs": count(t, curve_rows)})
    peak = max([r["estimated_bugs"] for r in curve] + [0])
    chosen, seen = [], set()
    for r in sorted([r for r in tag_rows if peak and r["estimated_bugs"] >= 0.75 * peak], key=lambda r: (-r["estimated_bugs"], -r["time"])):
        if r["sha"] not in seen and len(chosen) < 7:
            chosen.append({**r, "kind": "release_tag"})
            seen.add(r["sha"])
    pool_rows = sorted([r for r in curve if peak and r["estimated_bugs"] >= 0.75 * peak and r["sha"] not in seen], key=lambda r: (-r["estimated_bugs"], r["time"]))
    while len(chosen) < 10 and pool_rows:
        pick = pool_rows[0] if not chosen else max(pool_rows, key=lambda r: (min(abs(r["time"] - x["time"]) for x in chosen), r["estimated_bugs"]))
        chosen.append({**pick, "kind": "mainline"})
        seen.add(pick["sha"])
        pool_rows = [r for r in pool_rows if r["sha"] != pick["sha"]]
    chosen.sort(key=lambda r: (-r["estimated_bugs"], r["kind"] != "release_tag"))
    hints = {}
    for b in chosen:
        files = {}
        listing = git(gitdir, "ls-tree", "--name-only", b["sha"], check=False).stdout.split()
        for name in listing:
            if name in MANIFESTS or name.endswith((".csproj", ".sln", ".gemspec", ".cabal", ".nimble")):
                blob = git(gitdir, "show", "%s:%s" % (b["sha"], name), check=False)
                if blob.returncode == 0:
                    files[name] = blob.stdout[:4000]
        workflows = git(gitdir, "ls-tree", "--name-only", b["sha"], ".github/workflows/", check=False).stdout.split()
        for name in [w for w in workflows if w.endswith((".yml", ".yaml"))][:3]:
            blob = git(gitdir, "show", "%s:%s" % (b["sha"], name), check=False)
            if blob.returncode == 0:
                files[name] = blob.stdout[:4000]
        hints[b["sha"]] = files
    with tarfile.open(os.path.join(work, "patches.tar.gz"), "w:gz") as t:
        t.add(patch_dir, arcname="patches")
    write_json(out_path, {"repo": repo, "schema": "paper-scan-b-1", "status": "szz_done", "candidates": candidates, "prefilter_rejections": rejected,
                          "szz_intervals": len(intervals), "curve_peak": peak, "base_candidates": chosen, "base_hints": hints, "release_tags_on_history": len(tag_rows),
                          "curve_sample": curve[:: max(1, len(curve) // 400)], "timings": timings, "wall_seconds": round(time.time() - t0, 2)})


if __name__ == "__main__":
    if sys.argv[1] == "phase-a":
        phase_a(sys.argv[2], sys.argv[3], sys.argv[4])
    elif sys.argv[1] == "phase-b":
        threads = int(sys.argv[sys.argv.index("--threads") + 1]) if "--threads" in sys.argv else 8
        phase_b(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], threads)
    else:
        raise SystemExit("unknown phase")
