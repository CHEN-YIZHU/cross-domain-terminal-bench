#!/usr/bin/env python3
"""In-session helper of mtnative; runs on the evaluator interpreter (/opt/swesweep/python).

Every command prints one JSON report as its last stdout line.

  exports PRELUDE                 environment delta of sourcing PRELUDE (eval.sh's setup lines)
  evalcert EVAL PARSER STATUS     run the record's eval.sh, parse with its own parser, compare with test_status
  roots                           Go module roots of the repository (directories holding go.mod)
  checkout OUT                    tar.gz of tracked text files (mapping source), bounded size
  latent                          the working tree's production change vs `baseline`: size, test-file
                                  edits, visible-suite regressions against /env/base_tests.json
  diff OUT                        that production change as a binary-safe patch
  hidden FILE [--out F]           one new hidden test file run on the current tree, split into core/control
  grade TESTS (--oracle|--patch F) [--out F]
                                  the official grader (swesweep_grade.run_evaluation) on the baseline tree
  combine ORDER OUT               apply injections in order onto the tree (each kept one must stay
                                  individually reversible); golds = reverse of each on the combined tree
  matrix SPEC [--out F]           every subtask's hidden tests under each row of patches (none, one
                                  gold, all golds), as the official grader's targeted runs
  suites                          official suite types and their parameters (suite declaration agent)
  suite JSON                      declare the repository's suite (official swesweep_eval sections)
  check                           the declared suite: whole visible suite once, and the DeepSWE record's
                                  own tests (/tmp/mt/test.diff) through the suite's targeted mode
"""
import argparse
import gzip
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

SHARED = os.environ.get("SWESWEEP_SHARED", "/opt/swesweep-eval/shared")
sys.path.insert(0, SHARED)

OFFLINE = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
VOLATILE = {"PWD", "OLDPWD", "SHLVL", "_", "PS1", "PS2", "PROMPT_COMMAND", "BASH_EXECUTION_STRING", "HOSTNAME", "TERM", "COLUMNS", "LINES",
            "F2P_FILES", "P2P_FILES", "CTEST_REGEX", "GIT_RUN", "INSTALL_RUN", "TEST_ARGS", "TEST_CMD", "TEST_FILES", "EXIT_CODE", "OMNIGRIL_EXIT_CODE",
            "CONDA_SHLVL", "_CE_CONDA", "_CE_M"}


def report(value):
    text = json.dumps(value, ensure_ascii=False)
    path = os.environ.get("MT_REPORT")
    if path:
        try:
            Path(path).write_text(text)
        except OSError:
            pass
    sys.stdout.flush()
    print("@@MTREPORT@@ " + text, flush=True)


def offline():
    """Grading during construction keeps the network (user rule 2026-11-13: only the model's solving
    phase is offline); MT_OFFLINE=1 drops the proxy for a deliberate offline check."""
    if os.environ.get("MT_OFFLINE") != "1":
        return
    for k in OFFLINE:
        os.environ.pop(k, None)


def load():
    from swesweep_eval.eval.runner_config import load_eval_config
    bundle = json.loads(Path("/env/bundle.json").read_text())
    item = json.loads(Path("/env/item.json").read_text()) if Path("/env/item.json").exists() else {}
    config = load_eval_config(bundle["reproduction"], bundle["evaluation"], bundle["container_repo"])
    return bundle, item, config


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, errors="surrogateescape")


def base_passing():
    import swesweep_grade as G
    data = json.loads(Path("/env/base_tests.json").read_text())
    G._IGNORED_TESTS.clear()
    G._IGNORED_TESTS.update(data.get("ignored", []))
    G._GO_MODULE_ROOT = G.go_module_root(set(data.get("passing", [])) | set(data.get("ignored", [])))
    return frozenset(data.get("passing", []))


# --- comments / size (same rules as mtnative.langs) -------------------------------------------
def strip_comments(text, lc, bo, bc):
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith(lc, i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if bo and text.startswith(bo, i):
            j = text.find(bc, i + len(bo))
            out.append("\n" * text[i:(n if j < 0 else j)].count("\n"))
            i = n if j < 0 else j + len(bc)
            continue
        if ch in "\"'`":
            j = i + 1
            while j < n:
                if text[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if text[j] == ch or (ch != "`" and text[j] == "\n"):
                    break
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def size(diff, item):
    lc = item.get("line_comment", "//")
    bo, bc = (item.get("block_comment") or ["/*", "*/"])
    changed = functional = 0
    in_block = False
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "diff --git", "index ", "@@")) or not line.startswith(("+", "-")):
            continue
        changed += 1
        s = line[1:].strip()
        if in_block:
            if bc in s:
                in_block = False
                s = s.split(bc, 1)[1].strip()
            else:
                continue
        if bo and s.startswith(bo) and bc not in s[len(bo):]:
            in_block = True
            continue
        if strip_comments(s, lc, bo, bc).strip():
            functional += 1
    return {"production_changed_lines": changed, "production_functional_changed_lines": functional}


def is_test(path, item, config):
    from swesweep_eval.eval.suites.utils.evaluation import is_test_file
    return bool(re.search(item.get("test_path_re", r"$^"), path)) or is_test_file(path, config.test_dirs)


def new_file_patch(path, text):
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    body = "".join("+" + x for x in lines)
    return f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


def name_of(test_id):
    return test_id.split("::")[-1]


def split_outcomes(outcomes, item):
    """Core / control / other hidden tests by name marker: a prefix of the top-level test name (Go),
    else a substring of the test id (JUnit `class name`, jest `describe title`, ...)."""
    core, control, other = {}, {}, {}
    cp, kp = item.get("core_prefix", "TestCore_"), item.get("control_prefix", "TestControl_")
    for k, v in outcomes.items():
        if item.get("marker_mode", "prefix") == "prefix":
            top = name_of(k).split("/")[0]
            is_core, is_control = top.startswith(cp), top.startswith(kp)
        else:
            low = k.lower()
            is_core, is_control = cp in low, kp in low
        if is_core:
            core[k] = v
        elif is_control:
            control[k] = v
        else:
            other[k] = v
    return core, control, other


# --- commands ----------------------------------------------------------------------------------
def cmd_exports(a):
    before = dict(os.environ)
    script = Path(a.prelude).read_text(errors="surrogateescape")
    r = subprocess.run(["bash", "-c", "set -a\n" + script + "\nenv -0"], capture_output=True, timeout=600)
    after = {}
    for chunk in r.stdout.split(b"\0"):
        if b"=" in chunk:
            k, _, v = chunk.partition(b"=")
            after[k.decode(errors="replace")] = v.decode(errors="surrogateescape")
    delta = {k: v for k, v in after.items() if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) and k not in VOLATILE and not k.startswith("BASH_FUNC_")
             and before.get(k) != v and k not in OFFLINE}
    report({"ok": r.returncode == 0, "rc": r.returncode, "exports": delta, "stderr": r.stderr.decode(errors="replace")[-1500:]})


def run_capture(cmd, cwd, timeout, out_path, err_path, log_path):
    """Run `cmd` with stdout and stderr kept apart (records' parsers differ in which stream they read)
    and also merged in arrival order. Returns the exit code (124 on timeout)."""
    import signal
    import threading
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    lock = threading.Lock()
    with open(out_path, "wb") as fo, open(err_path, "wb") as fe, open(log_path, "wb") as fl:
        def pump(src, dst):
            while True:
                chunk = src.read1(65536) if hasattr(src, "read1") else src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
                with lock:
                    fl.write(chunk)
        threads = [threading.Thread(target=pump, args=(p.stdout, fo), daemon=True), threading.Thread(target=pump, args=(p.stderr, fe), daemon=True)]
        for t in threads:
            t.start()
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            rc = 124
        for t in threads:
            t.join(10)
    return rc


def cmd_evalcert(a):
    repo = a.workdir
    status = json.loads(Path(a.status).read_text())
    started = time.time()
    logs = {"merged": "/tmp/mt/eval.log", "stdout": "/tmp/mt/eval.out", "stderr": "/tmp/mt/eval.err"}
    rc = run_capture(["bash", a.eval], repo, a.timeout, logs["stdout"], logs["stderr"], logs["merged"])
    seconds = round(time.time() - started, 1)
    ok = lambda v: str(v).lower() in ("passed", "pass", "ok", "success")
    best = None
    for variant, path in logs.items():
        out = f"/tmp/mt/parsed-{variant}.json"
        pr = subprocess.run([sys.executable, a.parser, "--log", path, "--output", out], capture_output=True, text=True, timeout=600)
        try:
            parsed = json.loads(Path(out).read_text())
        except (OSError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and "tests" in parsed and isinstance(parsed["tests"], dict):
            parsed = parsed["tests"]
        res = {"log_variant": variant, "parser_rc": pr.returncode, "parser_err": pr.stderr[-600:], "parsed": len(parsed) if isinstance(parsed, dict) else None}
        score = 0
        for group in ("f2p", "p2p"):
            ids = status.get(group) or []
            good = [x for x in ids if isinstance(parsed, dict) and ok(parsed.get(x))]
            res[group] = len(ids)
            res[group + "_passed"] = len(good)
            res[group + "_bad_sample"] = [x for x in ids if x not in set(good)][:8]
            score += len(good)
        if best is None or score > best[0]:
            best = (score, res)
    res = {"eval_rc": rc, "seconds": seconds, **best[1]}
    if rc == 0 and (res.get("parsed") or 0) == 0:
        # Many Maven/Gradle/PHPUnit/Pest/CTest eval.sh scripts write JUnit XML or logs to files on disk
        # (target/surefire-reports/*.xml, build/test-results/**/*.xml, /tmp/*.xml, /tmp/*.log) instead of stdout.
        extra_files = []
        for root_dir in (repo, "/tmp"):
            for pat in ("**/surefire-reports/TEST-*.xml", "**/failsafe-reports/TEST-*.xml", "**/test-results/**/*.xml",
                        "*junit*.xml", "junit/*.xml", "eval_*.log", "test_*.log"):
                for fp in sorted(Path(root_dir).glob(pat))[:120]:
                    try:
                        if fp.is_file() and fp.stat().st_mtime >= started - 5 and fp.stat().st_size <= 5_000_000:
                            extra_files.append(fp)
                    except OSError:
                        pass
        extra_chunks = [fp.read_bytes() for fp in extra_files]
        candidates = []
        if extra_chunks:
            disk_log = "/tmp/mt/eval-disk.log"
            Path(disk_log).write_bytes(Path(logs["merged"]).read_bytes() + b"\n" + b"\n".join(extra_chunks))
            candidates.append(("disk_reports", disk_log))
            # Pure XML parsers (e.g. Pest/PHPUnit ET.parse) fail if console stdout is concatenated with XML:
            if len(extra_files) == 1:
                candidates.append(("single_disk_file", str(extra_files[0])))
            xml_bodies = []
            for b in extra_chunks:
                s_xml = b.decode("utf-8", "replace")
                s_xml = re.sub(r"<\?xml[^>]*\?>", "", s_xml).strip()
                if s_xml.startswith("<testsuites") and s_xml.endswith("</testsuites>"):
                    s_xml = re.sub(r"^<testsuites[^>]*>", "", s_xml)[:-len("</testsuites>")]
                if "<testcase" in s_xml or "<testsuite" in s_xml:
                    xml_bodies.append(s_xml)
            if xml_bodies:
                pure_xml = "/tmp/mt/eval-pure.xml"
                Path(pure_xml).write_text('<?xml version="1.0" encoding="UTF-8"?>\n<testsuites>\n' + "\n".join(xml_bodies) + "\n</testsuites>\n")
                candidates.append(("pure_xml_reports", pure_xml))
        for vname, cpath in candidates:
            out = f"/tmp/mt/parsed-{vname}.json"
            pr = subprocess.run([sys.executable, a.parser, "--log", cpath, "--output", out], capture_output=True, text=True, timeout=600)
            try:
                parsed = json.loads(Path(out).read_text())
            except (OSError, ValueError):
                parsed = None
            if isinstance(parsed, dict) and "tests" in parsed and isinstance(parsed["tests"], dict):
                parsed = parsed["tests"]
            if isinstance(parsed, dict) and len(parsed) > 0:
                dres = {"log_variant": vname, "parser_rc": pr.returncode, "parser_err": pr.stderr[-600:], "parsed": len(parsed)}
                score = 0
                for group in ("f2p", "p2p"):
                    ids = status.get(group) or []
                    good = [x for x in ids if ok(parsed.get(x))]
                    dres[group] = len(ids)
                    dres[group + "_passed"] = len(good)
                    dres[group + "_bad_sample"] = [x for x in ids if x not in set(good)][:8]
                    score += len(good)
                if score > best[0] or (best[0] == 0 and (res.get("parsed") or 0) == 0):
                    best = (score, dres)
                    res = {"eval_rc": rc, "seconds": seconds, **dres}
    res["log_tail"] = Path(logs["merged"]).read_text(errors="replace")[-1500:]
    git(repo, "reset", "--hard", "baseline", "-q")
    git(repo, "clean", "-fdq")
    report(res)


def cmd_roots(a):
    repo = a.workdir
    found = []
    for dirpath, dirnames, filenames in os.walk(repo):
        rel = os.path.relpath(dirpath, repo)
        parts = [] if rel == "." else rel.split(os.sep)
        dirnames[:] = [d for d in dirnames if d not in (".git", "vendor", "testdata", "node_modules", "third_party") and not d.startswith(".")]
        if "go.mod" in filenames:
            found.append("." if rel == "." else "/".join(parts))
    found.sort(key=lambda p: (p.count("/"), p))
    report({"roots": found})


def cmd_checkout(a):
    repo = a.workdir
    files = git(repo, "ls-files", "-z").stdout.split("\0")
    skip = set(a.skip.split(",")) if a.skip else set()
    exts = tuple(a.exts.split(",")) if a.exts else ()
    buf = io.BytesIO()
    kept = total = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for rel in files:
            if not rel or any(p in skip for p in rel.split("/")[:-1]):
                continue
            if exts and not rel.endswith(exts):
                continue
            p = Path(repo, rel)
            try:
                if p.is_symlink() or not p.is_file() or p.stat().st_size > a.max_file:
                    continue
                data = p.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:8000]:
                continue
            total += len(data)
            if total > a.max_total:
                break
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            t.addfile(info, io.BytesIO(data))
            kept += 1
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_bytes(buf.getvalue())
    report({"files": kept, "bytes": total, "archive_bytes": len(buf.getvalue()), "tracked": len([f for f in files if f])})


def _visible(config, item, repo):
    import swesweep_grade as G
    from swesweep_eval.eval.repository import ContainerRepository
    from swesweep_eval.eval.suites.utils.evaluation import OutputCapture, passed_set
    from swesweep_eval.infra.container_session import ContainerSession
    jobs = str(item.get("build_jobs", 4))
    with ContainerSession(image="local", runtime="local", sudo=False) as env:
        suite = config.resolved_suite()
        suite.stage(env)
        err = G._run_setup(env, config)
        if err:
            return {"valid": False, "error": "setup: " + err}
        if config.needs_build:
            built, berr, _ = G._build(ContainerRepository(env, repo), config, jobs)
            if not built:
                return {"valid": False, "error": "build failed: " + berr[-1200:]}
        G.drop_bytecode_caches(env, repo)
        post, timed_out, output = suite.run_all(env, repo, int(config.visible_timeout), OutputCapture(200000, 20000000), jobs)
    if timed_out or post is None:
        tail = (output or {}).get("text", "") if isinstance(output, dict) else str(output or "")
        return {"valid": False, "error": "visible suite timed out" if timed_out else "visible suite produced no report", "output_tail": tail[-2000:]}
    post = {G.normalize_test_id(k): v for k, v in post.items()}
    base = base_passing()
    regressions = sorted(base - passed_set(post))
    return {"valid": True, "n_passed": len(passed_set(post)), "regressions": regressions[:40], "n_regressions": len(regressions)}


def cmd_latent(a):
    offline()
    bundle, item, config = load()
    repo = config.repo
    files = [f for f in git(repo, "diff", "--name-only", "baseline").stdout.splitlines() if f]
    untracked_all = [f for f in git(repo, "ls-files", "--others", "--exclude-standard").stdout.splitlines() if f]
    # Untracked files that are not source files are test-run by-products (core dumps, caches, saved
    # outputs); they are cleaned before the final check and do not count as new files.
    src_exts = tuple(item.get("source_exts") or ())
    untracked = [f for f in untracked_all if not src_exts or f.endswith(src_exts)]
    tests = [f for f in files + untracked if is_test_like(f, item, config)]
    diff = git(repo, "diff", "baseline", "--", *files).stdout if files else ""
    rep = {"changed_files": files, "untracked_files": untracked[:30], "ignored_untracked": [f for f in untracked_all if f not in untracked][:30],
           "test_files_touched": tests, "size": size(diff, item)}
    problems = []
    if not files:
        problems.append("no production change yet")
    if untracked:
        problems.append("new files are not allowed (modify existing production files only); remove: " + ", ".join(untracked[:10]))
    if tests:
        problems.append("test files must not change: " + ", ".join(tests[:10]))
    policy = item.get("policy", {})
    s = rep["size"]
    if s["production_changed_lines"] < int(policy.get("minimum_production_changed_lines", 17)):
        problems.append(f"only {s['production_changed_lines']} changed production lines; at least {policy.get('minimum_production_changed_lines', 17)} needed (do not pad: they must all serve this one mechanism)")
    if s["production_functional_changed_lines"] < int(policy.get("minimum_functional_changed_lines", 16)):
        problems.append(f"only {s['production_functional_changed_lines']} functional (non-comment) changed lines; at least {policy.get('minimum_functional_changed_lines', 16)} needed")
    if files and not tests and not untracked:
        vis = _visible(config, item, repo)
        rep["visible"] = vis
        if not vis.get("valid"):
            problems.append("the visible test suite did not run on the changed tree: " + vis.get("error", "")[:600] + (("\n" + vis.get("output_tail", "")[-1200:]) if vis.get("output_tail") else ""))
        elif vis["n_regressions"]:
            problems.append(f"{vis['n_regressions']} pre-existing passing tests now fail (the defect must stay latent): " + ", ".join(vis["regressions"][:15]))
    rep["problems"] = problems
    rep["ok"] = not problems
    Path("/env/latent.json").write_text(json.dumps(rep))
    report(rep)


TEST_BUILD = re.compile(r"(^|/)(CMakeLists\.txt|Makefile(\.am|\.in)?|meson\.build|BUILD(\.bazel)?|SConscript|[^/]+\.cmake|[^/]+\.mk)$")
TEST_DIR = re.compile(r"(^|/)(tests?|testing|testsuite|unittests?|unit_tests?|gtests?|spec|specs)/")


def is_test_like(path, item, config):
    """A test file, or a build file that registers tests (inside a test directory)."""
    return is_test(path, item, config) or bool(TEST_BUILD.search(path) and TEST_DIR.search(path))


def test_changes(repo, item, config):
    """(binary-safe diff of the changes to test-like paths vs baseline, those paths, other changed paths)."""
    git(repo, "add", "-A")
    names = [n for n in git(repo, "diff", "--cached", "--name-only", "baseline").stdout.splitlines() if n]
    allowed = [n for n in names if is_test_like(n, item, config)]
    other = [n for n in names if n not in allowed]
    diff = subprocess.run(["git", "-C", repo, "diff", "--cached", "--binary", "baseline", "--", *allowed], capture_output=True).stdout if allowed else b""
    git(repo, "reset", "-q")
    return diff.decode("utf-8", "surrogateescape"), allowed, other


def cmd_patchmodes(a):
    import shutil
    import tempfile
    repo = a.workdir
    tmp = tempfile.mkdtemp(prefix="mt-patchmodes-")
    touched = set()
    for p in a.patches:
        for m in re.finditer(r"^diff --git a/(\S+) b/(\S+)", Path(p).read_text(errors="surrogateescape"), re.M):
            touched.update([m.group(1), m.group(2)])
    for rel in touched:
        src = Path(repo, rel)
        if src.is_file() and not src.is_symlink():
            dst = Path(tmp, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    modes, errors = {}, {}
    for p in a.patches:
        name = Path(p).name
        fwd = subprocess.run(["git", "apply", "--check", "--whitespace=nowarn", p], cwd=tmp, capture_output=True, text=True)
        if fwd.returncode == 0:
            subprocess.run(["git", "apply", "--whitespace=nowarn", p], cwd=tmp, capture_output=True)
            modes[name] = "apply"
            continue
        rev = subprocess.run(["git", "apply", "-R", "--check", "--whitespace=nowarn", p], cwd=tmp, capture_output=True, text=True)
        modes[name] = "present" if rev.returncode == 0 else "conflict"
        if modes[name] == "conflict":
            errors[name] = fwd.stderr[-600:]
    shutil.rmtree(tmp, ignore_errors=True)
    report({"modes": modes, "errors": errors, "touched": len(touched)})


def cmd_testdiff(a):
    bundle, item, config = load()
    diff, files, other = test_changes(config.repo, item, config)
    Path(a.out).write_text(diff, encoding="utf-8", errors="surrogateescape")
    report({"files": files, "ignored_non_test_changes": other[:30], "bytes": len(diff)})


def cmd_diff(a):
    bundle, item, config = load()
    repo = config.repo
    files = [f for f in git(repo, "diff", "--name-only", "baseline").stdout.splitlines() if f]
    diff = subprocess.run(["git", "-C", repo, "diff", "--binary", "baseline", "--", *files], capture_output=True).stdout if files else b""
    Path(a.out).write_bytes(diff)
    report({"files": files, "bytes": len(diff)})


def cmd_hidden(a):
    offline()
    import swesweep_grade as G
    from swesweep_eval.eval.suites.utils.evaluation import OutputCapture
    from swesweep_eval.infra.container_session import ContainerSession
    bundle, item, config = load()
    repo = config.repo
    if not a.file:
        # Patch mode: the hidden tests are every change to test files and test build files.
        diff, files, disallowed = test_changes(repo, item, config)
        if not diff.strip():
            report({"ok": False, "error": "no changes to test files yet" + (f" (changes outside the test tree are ignored: {disallowed[:8]})" if disallowed else "")})
            return
        rel = None
    else:
        rel = a.file[len(repo) + 1:] if a.file.startswith(repo + "/") else a.file
        path = Path(repo, rel)
        if not path.is_file():
            report({"ok": False, "error": f"no such test file: {rel}"})
            return
    if rel is None:
        pass
    elif git(repo, "cat-file", "-e", f"baseline:{rel}").returncode == 0:
        # A test source extended in place (C/C++ append mode): the hidden tests are its diff.
        diff = git(repo, "diff", "baseline", "--", rel).stdout
        if not diff.strip():
            report({"ok": False, "error": f"{rel} has no added tests"})
            return
    else:
        diff = new_file_patch(rel, path.read_text(errors="surrogateescape"))
    suite = config.resolved_suite()
    if os.path.exists("/env/base_tests.json"):
        base_passing()
    jobs = str(item.get("build_jobs", 4))
    with ContainerSession(image="local", runtime="local", sudo=False) as env:
        files, names = suite.targets(diff, env=env)
        if not files:
            report({"ok": False, "error": suite.no_targets})
            return
        suite.stage(env)
        err = G._run_setup(env, config)
        if err:
            report({"ok": False, "error": "setup: " + err})
            return
        if config.needs_build:
            from swesweep_eval.eval.repository import ContainerRepository
            built, berr, _ = G._build(ContainerRepository(env, repo), config, jobs)
            if not built:
                report({"ok": False, "error": "build failed: " + berr[-1500:]})
                return
        G.drop_bytecode_caches(env, repo)
        outcomes, timed_out, output = suite.run_selected(env, repo, files, names, int(config.test_timeout), OutputCapture(200000, 20000000), jobs)
    outcomes = {G.normalize_test_id(k): v for k, v in (outcomes or {}).items()}
    core, control, other = split_outcomes(outcomes, item)
    text = output.get("text", "") if isinstance(output, dict) else ""
    rep = {"ok": not timed_out and bool(outcomes), "timed_out": bool(timed_out), "targets": names, "core": core, "control": control, "other": other,
           "output_tail": text[-3000:]}
    if a.out:
        Path(a.out).write_text(json.dumps(rep))
    report(rep)


def cmd_grade(a):
    offline()
    import swesweep_grade as G
    tests = Path(a.tests)
    bundle = G.load_bundle(tests)
    patch = None if a.oracle else Path(a.patch).read_bytes()
    started = time.time()
    verdict = G.run_evaluation(bundle, tests, patch)
    verdict["seconds"] = round(time.time() - started, 1)
    if a.out:
        Path(a.out).write_text(json.dumps(verdict))
    subtasks = {sid: {"resolved": r.get("resolved"), "passed": r.get("passed", [])[:40], "failed": r.get("failed", [])[:40],
                      "error": (r.get("detail") or {}).get("error")} for sid, r in (verdict.get("subtasks") or {}).items()}
    report({"error": verdict.get("error"), "visible_ok": verdict.get("visible_ok"), "n_regressions": len(verdict.get("regressions") or []),
            "regressions": (verdict.get("regressions") or [])[:20], "subtasks": subtasks, "detail": {k: v for k, v in (verdict.get("detail") or {}).items() if k != "visible"},
            "seconds": verdict["seconds"]})


def _staged_diff(repo, ref):
    git(repo, "add", "-A")
    return subprocess.run(["git", "-C", repo, "diff", "--cached", "--binary", ref], capture_output=True).stdout


def cmd_combine(a):
    bundle, item, config = load()
    repo = config.repo
    order = json.loads(Path(a.order).read_text())
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    kept, skipped = [], {}
    for x in order:
        chk = git(repo, "apply", "--check", "--whitespace=nowarn", x["path"])
        if chk.returncode:
            skipped[x["id"]] = "does not apply on the combined tree: " + chk.stderr.strip()[-300:]
            continue
        git(repo, "apply", "--whitespace=nowarn", x["path"])
        bad = [k["id"] for k in kept + [x] if git(repo, "apply", "-R", "--check", "--whitespace=nowarn", k["path"]).returncode]
        if bad:
            git(repo, "apply", "-R", "--whitespace=nowarn", x["path"])
            skipped[x["id"]] = "would leave injections irreversible: " + ", ".join(bad)
            continue
        kept.append(x)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "combined")
    git(repo, "tag", "-f", "mt-combined")
    combined = subprocess.run(["git", "-C", repo, "diff", "--binary", "baseline", "mt-combined"], capture_output=True).stdout
    Path(out, "combined.diff").write_bytes(combined)
    golds = {}
    for k in kept:
        git(repo, "apply", "-R", "--whitespace=nowarn", k["path"])
        diff = _staged_diff(repo, "mt-combined")
        Path(out, f"gold-{k['id']}.diff").write_bytes(diff)
        golds[k["id"]] = len(diff)
        git(repo, "reset", "-q", "--hard", "mt-combined")
        git(repo, "clean", "-fdq")
    git(repo, "checkout", "-q", "baseline", "--", ".")
    git(repo, "clean", "-fdq")
    healthy = _staged_diff(repo, "mt-combined")
    Path(out, "gold-all.diff").write_bytes(healthy)
    git(repo, "reset", "-q", "--hard", "mt-combined")
    git(repo, "clean", "-fdq")
    report({"kept": [k["id"] for k in kept], "skipped": skipped, "golds": golds, "combined_bytes": len(combined), "all_gold_bytes": len(healthy)})


def cmd_matrix(a):
    offline()
    import swesweep_grade as G
    from swesweep_eval.eval.repository import ContainerRepository
    from swesweep_eval.eval.suites.utils.evaluation import OutputCapture
    from swesweep_eval.infra.container_session import ContainerSession
    bundle, item, config = load()
    spec = json.loads(Path(a.spec).read_text())
    if os.path.exists("/env/base_tests.json"):
        base_passing()
    jobs = str(item.get("build_jobs", 4))
    capture = OutputCapture(200000, 20000000)
    rows = {}
    with ContainerSession(image="local", runtime="local", sudo=False) as env:
        repo = ContainerRepository(env, config.repo)
        suite = config.resolved_suite()
        suite.stage(env)
        err = G._run_setup(env, config)
        if err:
            report({"ok": False, "error": "setup: " + err})
            return
        for row in spec["rows"]:
            cells = {}
            for st in spec["subtasks"]:
                repo.reset()
                if config.setup_cmd and config.needs_build:
                    G._run_setup(env, config)
                result = G._new_subtask_result()
                error = ""
                for p in row["patches"]:
                    ok, e = repo.apply_patch(p)
                    if not ok:
                        error = f"patch {os.path.basename(p)} did not apply: {e.strip()[:200]}"
                        break
                test_diff = Path(st["test"]).read_text(errors="surrogateescape")
                files, names = suite.targets(test_diff, env=env)
                if not error:
                    ok, e = repo.apply_patch(st["test"])
                    if not ok:
                        error = "hidden test patch did not apply: " + e.strip()[:200]
                if not error and not files:
                    error = suite.no_targets
                if not error:
                    G.drop_bytecode_caches(env, config.repo)
                    if config.needs_build:
                        G.prepare_incremental_build(repo, suite, [Path(p).read_text(errors="surrogateescape") for p in row["patches"]] + [test_diff])
                        built, berr, _ = G._build(repo, config, jobs)
                        if not built:
                            error = "build failed: " + berr[-600:]
                if not error:
                    G._run_targets(env, suite, config, files, names, capture, jobs, result, f2p=frozenset(st.get("f2p", [])))
                    error = (result.get("detail") or {}).get("error", "")
                cells[st["id"]] = {"resolved": bool(result.get("resolved")) and not error, "passed": result.get("passed", [])[:40],
                                   "failed": result.get("failed", [])[:40], "error": error}
            rows[row["label"]] = cells
        repo.reset()
    if a.out:
        Path(a.out).write_text(json.dumps(rows))
    report({"ok": True, "rows": rows})


def cmd_suites(a):
    import inspect
    from swesweep_eval.eval.suites.concrete import SUITE_TYPES
    for name, cls in sorted(SUITE_TYPES.items()):
        try:
            sig = str(inspect.signature(cls.__init__)).replace("(self, ", "(").replace("(self)", "()")
        except (TypeError, ValueError):
            sig = "(...)"
        doc = (inspect.getdoc(cls) or "").splitlines()[:1]
        print("%-28s %s  %s" % (name, sig, doc[0] if doc else ""))
    report({"ok": True, "n": len(SUITE_TYPES)})


def _check_extensible_suite(st):
    if not isinstance(st, dict):
        return
    stype = st.get("type")
    if stype in ("ctest-monolithic", "ctest-data", "cargo-snapshot", "cargo-flat-snapshot", "pytest-inline-case"):
        raise ValueError(f"suite type {stype!r} cannot run newly added hidden test files/cases independently; use an extensible per-case suite type (e.g. gtest, doctest, duckdb-unittest, ctest-path, cargo, pytest, phpunit, maven, gradle, jest, vitest, mocha, minitest) or write unsupported.txt if none applies")
    if stype == "doctest" and st.get("corpus_cases") and str(st.get("test_re", "")) in ("^$", ""):
        raise ValueError("doctest with empty test_re and hardcoded corpus_cases cannot select newly added hidden TEST_CASEs")
    if stype == "union":
        for member in st.get("suites") or []:
            _check_extensible_suite(member)
    if stype in ("repro-eval", "pytest-eval") and isinstance(st.get("suite") or st.get("target_suite"), dict):
        _check_extensible_suite(st.get("suite") or st.get("target_suite"))
    if stype in ("cargo", "cargo-sqllogic"):
        cargs = st.get("cargo_args")
        flat_args = [x for v in cargs.values() for x in (v or [])] if isinstance(cargs, dict) else list(cargs or [])
        if "--" in flat_args or "--test" in flat_args:
            raise ValueError("cargo_args must not contain '--' test-name filters or '--test <target>' (hidden tests are added as new integration test files and would be filtered out); put crate/feature flags only in cargo_args, and use eval_args on type 'cargo' if visible runs need specific arguments")
    for k in ("mvn_args", "gradle_args"):
        for arg in st.get(k) or ():
            sarg = str(arg)
            if sarg.startswith(("-Dtest=", "-Dit.test=", "--tests=")) or sarg == "--tests":
                raise ValueError(f"{k} must not hardcode test selectors ({sarg!r}): newly added hidden test classes would be excluded! Remove {sarg!r} so Maven/Gradle runs the module's tests and targeted hidden classes.")
    for k in ("phpunit_args", "pytest_args", "jest_args", "vitest_args", "mocha_args", "rspec_args", "extra_args"):
        args = [str(x) for x in (st.get(k) or ())]
        for a in args:
            if a in ("-k", "--filter", "-t", "--testNamePattern", "--grep") or a.startswith(("-k=", "--filter=", "--testNamePattern=", "--grep=")):
                raise ValueError(f"{k} must not contain test-name filters ({a!r}): newly added mtcore/mtcontrol hidden tests would be filtered out!")
            if a.startswith("--path=") or (any(a.endswith(ext) for ext in (".py", ".php", ".js", ".ts", ".rb")) and ("test" in a.lower() or "spec" in a.lower()) and "bootstrap" not in a.lower()):
                raise ValueError(f"{k} must not hardcode specific test files ({a!r}): newly added hidden test files must be runnable!")


def cmd_suite(a):
    from swesweep_eval.eval.runner_config import load_eval_config
    item = json.loads(Path("/env/item.json").read_text()) if Path("/env/item.json").exists() else {}
    try:
        data = json.loads(a.spec)
        root = str(data.pop("root", "") or "").strip().strip("/")
        if root and (root.startswith(".") or ".." in root.split("/") or not os.path.isdir(os.path.join(item["workdir"], root))):
            raise ValueError(f"root {root!r} is not a directory of the repository")
        repro = data.get("reproduction", {})
        eval_sec = data.get("evaluation", {})
        if isinstance(repro, dict):
            _check_extensible_suite(repro.get("suite"))
        if isinstance(eval_sec, dict) and isinstance(eval_sec.get("suite"), dict):
            _check_extensible_suite(eval_sec.get("suite"))
        bundle = {"container_repo": item["workdir"].rstrip("/") + ("/" + root if root else ""), "build_jobs": int(data.pop("build_jobs", 4)),
                  "reproduction": repro, "evaluation": eval_sec, "mt_root": root}
        config = load_eval_config(bundle["reproduction"], bundle["evaluation"], bundle["container_repo"])
        config.resolved_suite()
    except Exception as error:  # noqa: BLE001 - reported to the agent
        report({"ok": False, "error": f"{type(error).__name__}: {str(error)[:800]}"})
        return
    Path("/env/bundle.json").write_text(json.dumps(bundle, indent=1))
    report({"ok": True, "bundle": bundle})


def reroot(diff, root):
    """A patch made at the repository root, restricted to `root` and made relative to it."""
    if not root:
        return diff
    pre = root.rstrip("/") + "/"
    out = []
    for part in re.split(r"(?m)^(?=diff --git )", diff):
        m = re.match(r"diff --git a/(\S+) b/(\S+)", part)
        if not m:
            continue
        if not (m.group(1).startswith(pre) or m.group(2).startswith(pre)):
            continue
        part = re.sub(r"(?m)^(diff --git a/|--- a/|\+\+\+ b/|rename from |rename to |copy from |copy to )" + re.escape(pre), r"\1", part)
        part = re.sub(r"(?m)^(diff --git a/\S+ b/)" + re.escape(pre), r"\1", part)
        out.append(part)
    return "".join(out)


def _reference_run(timeout):
    import swesweep_grade as G
    from swesweep_eval.eval.repository import ContainerRepository
    from swesweep_eval.eval.suites.utils.evaluation import OutputCapture, passed_set
    from swesweep_eval.infra.container_session import ContainerSession
    diff_path = Path("/tmp/mt/test.diff")
    if not diff_path.exists() or not diff_path.read_text(errors="surrogateescape").strip():
        return {"skipped": "the record has no test patch"}
    bundle, item, config = load()
    suite = config.resolved_suite()
    jobs = str(bundle.get("build_jobs", 4))
    diff = reroot(diff_path.read_text(errors="surrogateescape"), bundle.get("mt_root", ""))
    if not diff.strip():
        return {"error": f"the record's test patch touches nothing under the root {bundle.get('mt_root')!r}"}
    with ContainerSession(image="local", runtime="local", sudo=False) as env:
        files, names = suite.targets(diff, env=env)
        if not files:
            return {"error": "the suite selects nothing from the record's test patch: " + suite.no_targets}
        suite.stage(env)
        err = G._run_setup(env, config)
        if err:
            return {"error": "setup: " + err}
        if config.needs_build:
            built, berr, _ = G._build(ContainerRepository(env, config.repo), config, jobs)
            if not built:
                return {"error": "build failed: " + berr[-1500:]}
        G.drop_bytecode_caches(env, config.repo)
        outcomes, timed_out, output = suite.run_selected(env, config.repo, files, names, min(timeout, int(config.test_timeout)), OutputCapture(200000, 20000000), jobs)
    outcomes = outcomes or {}
    failed = sorted(k for k, v in outcomes.items() if v in ("failed", "error"))
    text = output.get("text", "") if isinstance(output, dict) else ""
    return {"files": list(files)[:20], "names": list(names)[:20], "n_passed": len(passed_set(outcomes)), "n_failed": len(failed), "failed": failed[:20],
            "timed_out": bool(timed_out), "sample_ids": sorted(outcomes)[:10], "output_tail": text[-2500:]}


def cmd_check(a):
    if not Path("/env/bundle.json").exists():
        report({"ok": False, "error": "declare the suite first: ftool suite '<json>'"})
        return
    drv = subprocess.run(["bash", "-c", f". /env/env.sh; SWESWEEP_SHARED={SHARED} {sys.executable} -E /opt/swesweep-eval/driver.py base --runs 1 --out /env/check-base.json"],
                         capture_output=True, text=True, errors="replace", timeout=a.timeout + 600)
    base = json.loads(Path("/env/check-base.json").read_text()) if Path("/env/check-base.json").exists() else {}
    run = (base.get("runs") or [{}])[0]
    try:
        ref = _reference_run(a.timeout)
    except Exception as error:  # noqa: BLE001
        ref = {"error": f"{type(error).__name__}: {str(error)[:600]}"}
    rep = {"valid": bool(run.get("valid")) and not run.get("timed_out"), "n_total": run.get("n_total"), "n_passed": run.get("n_passed"),
           "seconds": run.get("seconds"), "error": base.get("error"), "sample_failures": (base.get("sample_failures") or [])[:20],
           "output_tail": (run.get("output_tail") or "")[-2500:], "reference_tests": ref, "driver_rc": drv.returncode, "driver_err": drv.stderr[-1500:]}
    rep["ok"] = bool(rep["valid"] and (rep["n_passed"] or 0) >= 5 and not ref.get("error") and (ref.get("skipped") or (ref.get("n_passed", 0) > 0 and ref.get("n_failed", 1) == 0)))
    Path("/env/check.json").write_text(json.dumps(rep))
    report(rep)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("exports"); s.add_argument("prelude")
    s = sub.add_parser("evalcert"); s.add_argument("eval"); s.add_argument("parser"); s.add_argument("status"); s.add_argument("--workdir", required=True); s.add_argument("--timeout", type=int, default=3600)
    s = sub.add_parser("roots"); s.add_argument("--workdir", required=True)
    s = sub.add_parser("checkout"); s.add_argument("out"); s.add_argument("--workdir", required=True); s.add_argument("--skip", default=""); s.add_argument("--exts", default="")
    s.add_argument("--max-file", type=int, default=1_000_000); s.add_argument("--max-total", type=int, default=150_000_000)
    sub.add_parser("latent")
    s = sub.add_parser("diff"); s.add_argument("out")
    s = sub.add_parser("hidden"); s.add_argument("file", nargs="?", default=""); s.add_argument("--out", default="")
    s = sub.add_parser("testdiff"); s.add_argument("out")
    s = sub.add_parser("patchmodes"); s.add_argument("patches", nargs="+"); s.add_argument("--workdir", required=True)
    s = sub.add_parser("grade"); s.add_argument("tests"); g = s.add_mutually_exclusive_group(required=True); g.add_argument("--oracle", action="store_true"); g.add_argument("--patch"); s.add_argument("--out", default="")
    s = sub.add_parser("combine"); s.add_argument("order"); s.add_argument("out")
    s = sub.add_parser("matrix"); s.add_argument("spec"); s.add_argument("--out", default="")
    sub.add_parser("suites")
    s = sub.add_parser("suite"); s.add_argument("spec")
    s = sub.add_parser("check"); s.add_argument("--timeout", type=int, default=3600)
    s = sub.add_parser("mutant-check"); s.add_argument("file", nargs="?")
    a = p.parse_args()
    if a.cmd == "mutant-check":
        report({"ok": False, "error": "run `ftool mutant-check <file>` as a standalone command (not chained with other commands, no pipes or redirections)"})
        return
    {"exports": cmd_exports, "evalcert": cmd_evalcert, "roots": cmd_roots, "checkout": cmd_checkout, "latent": cmd_latent,
     "diff": cmd_diff, "hidden": cmd_hidden, "grade": cmd_grade, "combine": cmd_combine, "matrix": cmd_matrix,
     "suites": cmd_suites, "suite": cmd_suite, "check": cmd_check, "testdiff": cmd_testdiff,
     "patchmodes": cmd_patchmodes}[a.cmd](a)


if __name__ == "__main__":
    main()
