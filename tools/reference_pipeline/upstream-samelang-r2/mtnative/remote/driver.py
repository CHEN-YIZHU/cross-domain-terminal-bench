#!/usr/bin/env python3
"""Runs INSIDE a CCE session with the official evaluator (Python >= 3.11 at /opt/swesweep).

Construction-time checks use the official grader's own primitives (`swesweep_grade.py` in the
copied `tests/shared`), so construction verdicts and final grading run the same code:

  base     --runs N            : N pristine visible-suite runs -> passing in all / unstable
  repro    --item ITEM.json    : R1 apply checks + R2 (test patch only vs gold+test)
  hidden   --item ITEM.json --runs N : hidden tests with gold applied, N times (B.6)
  r5       --item ITEM.json    : gold alone, full visible suite vs stable base set (R5)

The bundle (`swesweep_eval.json` draft: container_repo, reproduction, evaluation, build_jobs)
lives at /env/bundle.json; stable base results at /env/base_tests.json.
"""
import argparse
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SHARED = os.environ.get("SWESWEEP_SHARED", "/opt/swesweep-eval/shared")
sys.path.insert(0, SHARED)

import swesweep_grade as G  # noqa: E402
from swesweep_eval.eval.repository import ContainerRepository  # noqa: E402
from swesweep_eval.eval.runner_config import load_eval_config  # noqa: E402
from swesweep_eval.eval.suites.utils.evaluation import OutputCapture, passed_set  # noqa: E402
from swesweep_eval.infra.container_session import ContainerSession  # noqa: E402

OFFLINE_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def offline():
    """mtnative copy of paperpipe's driver: construction-time grading keeps the network (user rule
    2026-11-13, only the model's solving phase is offline); MT_OFFLINE=1 restores the offline run."""
    if os.environ.get("MT_OFFLINE") != "1":
        return
    for key in OFFLINE_KEYS:
        os.environ.pop(key, None)


def load_bundle():
    bundle = json.loads(Path("/env/bundle.json").read_text())
    config = load_eval_config(bundle["reproduction"], bundle["evaluation"], bundle["container_repo"])
    return bundle, config


def setup_ignored(path="/env/base_tests.json"):
    G._IGNORED_TESTS.clear()
    p = Path(path)
    if p.exists():
        data = json.loads(p.read_text())
        G._IGNORED_TESTS.update(data.get("ignored", []))
        G._GO_MODULE_ROOT = G.go_module_root(set(data.get("passing", [])) | set(data.get("ignored", [])))
        return frozenset(data.get("passing", []))
    return frozenset()


def write(path, value):
    tmp = path + ".tmp"
    Path(tmp).write_text(json.dumps(value))
    os.replace(tmp, path)


def cmd_base(args):
    offline()
    bundle, config = load_bundle()
    suite = config.resolved_suite()
    jobs = str(int(bundle.get("build_jobs", 8)))
    runs = []
    with ContainerSession(image="local", runtime="local", sudo=False) as env:
        repo = ContainerRepository(env, config.repo)
        suite.stage(env)
        err = G._run_setup(env, config)
        if err:
            write(args.out, {"error": "setup: " + err})
            return
        if config.needs_build:
            # A fresh session has no build of this tree yet: build it once, as grading does after a patch.
            repo.reset()
            built, berr, _ = G._build(repo, config, jobs)
            if not built:
                write(args.out, {"error": "build failed: " + berr[-1500:]})
                return
        for n in range(args.runs):
            repo.reset()
            G.drop_bytecode_caches(env, config.repo)
            t = time.monotonic()
            capture = OutputCapture(200000, 20000000)
            outcomes, timed_out, output = suite.run_all(env, config.repo, int(config.visible_timeout), capture, jobs)
            row = {"run": n, "seconds": round(time.monotonic() - t, 2), "timed_out": bool(timed_out), "valid": outcomes is not None}
            if outcomes is not None:
                normalized = {G.normalize_test_id(k): v for k, v in outcomes.items()}
                row["outcomes"] = normalized
                row["n_passed"] = len(passed_set(normalized))
                row["n_total"] = len(normalized)
            else:
                row["output_tail"] = str(output)[-4000:] if output is not None else ""
            runs.append(row)
            write(args.out + ".partial", {"runs": runs})
    valid = [r for r in runs if r["valid"] and not r["timed_out"]]
    passing = None
    ever = set()
    seen = set()
    for r in valid:
        p = passed_set(r["outcomes"])
        passing = p if passing is None else passing & p
        ever |= p
        seen |= set(r["outcomes"])
    passing = passing or set()
    result = {"runs": [{k: v for k, v in r.items() if k != "outcomes"} for r in runs], "n_valid_runs": len(valid), "requested_runs": args.runs,
              "passing": sorted(passing) if len(valid) == args.runs else [], "ignored": sorted(seen - passing) if len(valid) == args.runs else [],
              "ever_passing": sorted(ever) if len(valid) == args.runs else [], "complete": len(valid) == args.runs}
    if valid:
        result["sample_failures"] = sorted(k for k, v in valid[0]["outcomes"].items() if v in ("failed", "error"))[:50]
    write(args.out, result)


def _tests_dir(item):
    """Materialize a one-subtask tests/ tree that the grader helpers read."""
    root = Path(tempfile.mkdtemp(prefix="sw-item-"))
    sid = item["id"]
    (root / "subtasks" / sid).mkdir(parents=True)
    (root / "oracle").mkdir()
    shutil.copy(item["test_patch"], root / "subtasks" / sid / "test.patch")
    shutil.copy(item["gold_patch"], root / "oracle" / f"{sid}.patch")
    return root, sid


def _session_run(fn, args):
    offline()
    bundle, config = load_bundle()
    setup_ignored()
    suite = config.resolved_suite()
    jobs = str(int(bundle.get("build_jobs", 8)))
    item = json.loads(Path(args.item).read_text())
    tests_dir, sid = _tests_dir(item)
    try:
        with ContainerSession(image="local", runtime="local", sudo=False) as env:
            repo = ContainerRepository(env, config.repo)
            suite.stage(env)
            err = G._run_setup(env, config)
            if err:
                return {"error": "setup: " + err}
            return fn(env, repo, suite, config, tests_dir, sid, jobs, item, bundle)
    finally:
        shutil.rmtree(tests_dir, ignore_errors=True)


def _check_apply(repo, path):
    repo.reset()
    ok = repo.patch_applies(path)
    return ok


def cmd_repro(args):
    def fn(env, repo, suite, config, tests_dir, sid, jobs, item, bundle):
        out = {"id": sid}
        out["gold_applies"] = _check_apply(repo, item["gold_patch"])
        out["test_applies"] = _check_apply(repo, item["test_patch"])
        if not (out["gold_applies"] and out["test_applies"]):
            out["status"] = "r1_failed"
            return out
        capture = OutputCapture(200000, 20000000)
        repo.reset()
        buggy, _ = G._run_hidden_tests(env, repo, suite, config, tests_dir, sid, capture, jobs, f2p=frozenset())
        fixed, _ = G._grade_on_gold(env, repo, suite, config, tests_dir, sid, capture, jobs, None, f2p=frozenset())
        repo.reset()
        out["buggy"] = {k: buggy.get(k) for k in ("passed", "failed", "targeted", "resolved", "test_applied", "detail")}
        out["fixed"] = {k: fixed.get(k) for k in ("passed", "failed", "targeted", "resolved", "test_applied", "detail")}
        fixed_pass = set(fixed.get("passed") or [])
        buggy_pass = set(buggy.get("passed") or [])
        f2p = sorted(fixed_pass - buggy_pass)
        out["f2p"] = f2p
        if not fixed.get("resolved"):
            out["status"] = "fixed_not_resolved"
        elif not f2p:
            out["status"] = "no_f2p"
        else:
            out["status"] = "reproduced"
        return out

    write(args.out, _session_run(fn, args))


def cmd_hidden(args):
    def fn(env, repo, suite, config, tests_dir, sid, jobs, item, bundle):
        rows = []
        for n in range(args.runs):
            capture = OutputCapture(200000, 20000000)
            fixed, _ = G._grade_on_gold(env, repo, suite, config, tests_dir, sid, capture, jobs, None, f2p=frozenset(item.get("f2p", [])))
            missing = sorted(set(item.get("f2p", [])) - set(fixed.get("passed") or []))
            rows.append({"run": n, "resolved": bool(fixed.get("resolved")), "f2p_missing": missing, "error": (fixed.get("detail") or {}).get("error")})
            if not fixed.get("resolved") or missing:
                break
        repo.reset()
        ok = len(rows) == args.runs and all(r["resolved"] and not r["f2p_missing"] for r in rows)
        return {"id": sid, "status": "hidden_stable" if ok else "hidden_unstable", "runs": rows}

    write(args.out, _session_run(fn, args))


def cmd_r5(args):
    def fn(env, repo, suite, config, tests_dir, sid, jobs, item, bundle):
        base_pass = setup_ignored()
        out = {"visible_ok": True, "regressions": [], "subtasks": {}, "detail": {}, "timings": {}, "output": {}}
        repo.reset()
        gold = Path(item["gold_patch"]).read_bytes()
        built = G._apply_agent_patch(repo, suite, config, gold, jobs, out)
        if not built or not out["detail"].get("agent_patch_applied", False):
            repo.reset()
            return {"id": sid, "status": "gold_apply_or_build_failed", "detail": {k: out["detail"].get(k) for k in ("agent_patch_error", "build_error", "agent_patch_applied")}}
        G.drop_bytecode_caches(env, config.repo)
        capture = OutputCapture(200000, 20000000)
        post, timed_out, _ = suite.run_all(env, config.repo, int(config.visible_timeout), capture, jobs)
        error = G._compare_visible(post, timed_out, base_pass, False, out, passed_set)
        repo.reset()
        if error:
            return {"id": sid, "status": "r5_unmeasurable", "error": error}
        return {"id": sid, "status": "r5_ok" if not out["regressions"] else "r5_breaks_base_tests", "regressions": out["regressions"][:50]}

    write(args.out, _session_run(fn, args))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("base")
    b.add_argument("--runs", type=int, default=1)
    b.add_argument("--out", default="/env/base_runs.json")
    for name in ("repro", "hidden", "r5"):
        s = sub.add_parser(name)
        s.add_argument("--item", required=True)
        s.add_argument("--out", required=True)
        if name == "hidden":
            s.add_argument("--runs", type=int, default=10)
    args = p.parse_args()
    {"base": cmd_base, "repro": cmd_repro, "hidden": cmd_hidden, "r5": cmd_r5}[args.cmd](args)


if __name__ == "__main__":
    main()
