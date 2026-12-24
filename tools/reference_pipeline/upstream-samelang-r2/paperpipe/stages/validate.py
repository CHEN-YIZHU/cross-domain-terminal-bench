"""S12 final check: rebuild the task from its Dockerfile and grade with the official test.sh.

Default backend (user decision 2026-11-13: downloads and uploads run in CCE, not on D1):
`run()` executes tests/Dockerfile step by step in a fresh 16-CPU / 64-GB CCE session started from
the CCR copy of the Dockerfile's base image (same digest), runs solution/solve.sh and the
[[verifier.collect]] command, then runs /tests/test.sh offline for the oracle patch and for an
empty patch. `run_d1()` keeps the podman build on D1 for manual spot checks.

D1 podman flow (run_d1):

Mirrors the Harbor flow of the official tasks: the agent sandbox is built from
environment/Dockerfile, the oracle (solution/solve.sh) runs in it and the [[verifier.collect]]
command extracts /logs/artifacts/model.patch; a separate verifier container built from
tests/Dockerfile (network disabled) receives that patch and runs /tests/test.sh. The oracle must
score 1.0 and an empty patch must grade cleanly below 1.0, both without grader failure.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import time
import tomllib
from typing import Any

from ..cce import Slots
from ..common import ROOT, config, note_session_lost, read, record_stage, repo_dir, save, session_size, stage_result, write_text


def _run(args: list[str], log: pathlib.Path, timeout: int) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as f:
        f.write(("\n$ " + " ".join(args) + "\n").encode())
        f.flush()
        try:
            return subprocess.run(args, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            f.write(b"\n[timeout]\n")
            return 124


def _grade(tag: str, patch: bytes, work: pathlib.Path, cfg: dict[str, Any], timeout: int) -> dict[str, Any]:
    logs = work / "logs"
    if logs.exists():
        shutil.rmtree(logs)
    (logs / "artifacts").mkdir(parents=True)
    (logs / "verifier").mkdir(parents=True)
    (logs / "artifacts" / "model.patch").write_bytes(patch)
    started = time.time()
    rc = _run(["podman", "run", "--rm", "--network=none", f"--cpus={cfg.get('task_cpu', 16)}", f"--memory={cfg.get('task_memory_gib', 64)}g",
               "-v", f"{logs}:/logs", f"{tag}-verifier", "bash", "/tests/test.sh"], work / "verifier.log", timeout)
    reward_path = logs / "verifier" / "reward.json"
    reward = json.loads(reward_path.read_text()) if reward_path.exists() else None
    eval_path = logs / "verifier" / "eval.json"
    detail = json.loads(eval_path.read_text()) if eval_path.exists() else None
    detail = detail if isinstance(detail, dict) else {}
    return {"rc": rc, "reward": reward, "seconds": round(time.time() - started, 1),
            "subtasks": {s.get("subtask_id"): s.get("resolved") for s in detail.get("subtasks") or [] if isinstance(s, dict)},
            "regressions": (detail.get("regressions") or [])[:20], "error": detail.get("error")}


def run_d1(repo: str) -> dict:
    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "validate")
    if done and done.get("status") in ("validated", "validation_failed"):
        return done
    pkg = read(out / "package.json")
    task_dir = pathlib.Path(pkg["task_dir"])
    meta = tomllib.loads((task_dir / "task.toml").read_text())
    task = pkg["task"]
    tag = f"localhost/paperpipe/{task}"
    work = ROOT / "validate" / task
    work.mkdir(parents=True, exist_ok=True)
    slots = Slots("d1-validate", int(cfg.get("d1_validate_slots", 4)))
    slots.acquire()
    started = time.time()
    try:
        result: dict[str, Any] = {}
        build_timeout = int(meta["environment"].get("build_timeout_sec", 14400))

        def build(name: str, dockerfile: pathlib.Path, context: pathlib.Path) -> int:
            # Builds fetch from docker.io, GitHub and package mirrors; D1's network to them has
            # transient failures, so a build gets three tries before the run is called off.
            rc = 1
            for attempt in range(3):
                rc = _run(["podman", "build", "--pull=missing", "--layers=false", "--label", f"paperpipe.task={task}", "-t", f"{tag}-{name}", "-f", str(dockerfile), str(context)],
                          work / f"build-{name}.log", build_timeout)
                if rc == 0:
                    break
                time.sleep(30 * (attempt + 1))
            result[f"build_{name}_rc"] = rc
            return rc

        rc = build("env", task_dir / "environment" / "Dockerfile", task_dir / "environment")
        if rc == 0:
            rc = build("verifier", task_dir / "tests" / "Dockerfile", task_dir / "tests")
        if rc != 0:
            # Not a verdict on the task: the drive retries it later.
            return record_stage(repo, "validate", {"status": "validation_infra_error", "reason": "image_build_failed", **result, "wall_seconds": time.time() - started}) and read(out / "validate.json")
        # Oracle patch from the agent sandbox, exactly as the collect hook extracts it.
        name = f"paperpipe-oracle-{task}-{time.time_ns()}"
        collect = meta["verifier"]["collect"][0]["command"]
        steps = [["podman", "run", "-d", "--name", name, f"{tag}-env"],
                 ["podman", "cp", str(task_dir / "solution" / "solve.sh"), f"{name}:/tmp/solve.sh"],
                 ["podman", "exec", name, "bash", "/tmp/solve.sh"],
                 ["podman", "exec", name, "bash", "-c", collect],
                 ["podman", "cp", f"{name}:/logs/artifacts/model.patch", str(work / "oracle.patch")]]
        try:
            for step in steps:
                rc = _run(step, work / "oracle.log", 1800)
                if rc != 0:
                    return record_stage(repo, "validate", {"status": "validation_failed", "reason": "oracle_collect_failed", "step": step[1:3], **result}) and read(out / "validate.json")
        finally:
            _run(["podman", "rm", "-f", name], work / "oracle.log", 300)
        timeout = int(meta["verifier"].get("timeout_sec", 12000))
        result["oracle"] = _grade(tag, (work / "oracle.patch").read_bytes(), work / "oracle", cfg, timeout)
        result["empty"] = _grade(tag, b"", work / "empty", cfg, timeout)
        oracle_reward = (result["oracle"]["reward"] or {}).get("reward")
        empty_reward = (result["empty"]["reward"] or {}).get("reward")
        failed = [k for k in ("oracle", "empty") if (result[k]["reward"] or {}).get("grader_failed") or result[k]["reward"] is None]
        ok = oracle_reward == 1.0 and empty_reward is not None and empty_reward < 1.0 and not failed
        missing = [k for k in ("oracle", "empty") if result[k]["reward"] is None]
        status = "validated" if ok else ("validation_infra_error" if missing else "validation_failed")
        reason = None if ok else ("grader_failed:" + ",".join(failed) if failed else f"oracle_reward={oracle_reward} empty_reward={empty_reward}")
        save(work / "result.json", result)
        return record_stage(repo, "validate", {"status": status, "reason": reason, "oracle_reward": oracle_reward, "empty_reward": empty_reward,
                                               "n_subtasks": pkg["n_subtasks"], "detail": result, "wall_seconds": time.time() - started}) and read(out / "validate.json")
    finally:
        slots.release()
        if cfg.get("validate_remove_images", True):
            # Built images live in the podman storage on the local disk: keep nothing per task.
            # Base images (docker.io, pinned by digest) stay as a shared, bounded cache.
            subprocess.run(["podman", "rmi", "-f", f"{tag}-env", f"{tag}-verifier"], capture_output=True)
            leftovers = subprocess.run(["podman", "images", "-q", "--filter", f"label=paperpipe.task={task}"], capture_output=True, text=True).stdout.split()
            if leftovers:
                subprocess.run(["podman", "rmi", "-f", *leftovers], capture_output=True)


def _reward_files(s, prefix: str) -> dict[str, Any]:
    """reward.json and eval.json from the verifier, read in chunks.

    eval.json carries every visible test's outcome and passes 1 MiB for large suites; a single
    `cat` came back cut off (unparseable) until 2026-11-15.
    """
    from ..cce import CCEError

    out: dict[str, Any] = {}
    for name in ("reward.json", "eval.json"):
        try:
            out[name] = json.loads(s.get_bytes(f"/logs/verifier/{name}").decode("utf-8", "surrogateescape"))
        except (CCEError, ValueError):
            out[name] = None
    return out


def _sentinel_flakes(value: dict[str, Any]) -> list[str] | None:
    """Visible tests that failed on a pristine tree during validation, when that alone failed it.

    The oracle run grades every subtask on its gold patch after a visible run of the pristine
    tree (plus the oracle marker); a stored base-passing test that fails there trips the
    grader's environment sentinel. If every subtask still resolved, the failures are tests that
    passed in all 10 recorded base runs but not here: flaky. The empty-patch run's visible
    regressions are pristine-tree failures too and are added.
    """
    detail = value.get("detail") or {}
    oracle, empty = detail.get("oracle") or {}, detail.get("empty") or {}
    reward = oracle.get("reward") or {}
    if not str(oracle.get("error") or "").startswith("environment sentinel"):
        return None
    if not reward.get("n_subtasks") or reward.get("n_resolved") != reward.get("n_subtasks"):
        return None
    flaky = set(oracle.get("regressions") or []) | set(empty.get("regressions") or [])
    return sorted(flaky) or None


def run(repo: str) -> dict:
    """CCE backend: Dockerfile replay + official grader, oracle and empty patch.

    Flaky-test repair (2026-11-15): when the only failure is the grader's environment sentinel
    (every subtask resolved, a few stored base-passing tests failed on the pristine tree), those
    tests are flaky in the task environment. They move from the passing to the ignored base
    tests (as B.6 does for tests unstable across the 10 base runs), the task is packaged again
    and validated again, at most `flaky_repair_rounds` times and only while the excluded tests
    stay within `flaky_repair_share` of the base-passing tests.

    Reference-fix misses (2026-11-15): when the only failure is that the reference fix left a few
    subtasks unresolved (decocms/studio: 134 of 135; hidden tests that passed 10 of 10 times in
    QC), those subtasks are left out, the task is packaged again and validated again, at most
    `oracle_repair_rounds` times, for at most `flaky_repair_share` of the subtasks (at least
    one) and only while `min_bugs_per_task` subtasks remain.

    Transient failures (2026-11-15): when the sentinel failed in only one of the two grader runs
    and the other run's visible suite was clean, the task is validated once more as it is
    (`validate_rerun_rounds`), if the failing tests are too many for the flaky-test repair.
    """
    from . import package

    cfg = config()
    out = repo_dir(repo)
    done = stage_result(repo, "validate")
    if done and done.get("status") in ("validated", "validation_failed"):
        status = read(out / "status.json", {}) if (out / "status.json").exists() else {}
        if status.get("stage") != "validate":
            # A final verdict whose status line was overwritten later (a repackage, then the
            # process stopped): put the verdict back, so the drive stops picking the repository.
            save(out / "status.json", {**status, "repo": repo, "stage": "validate", "status": done["status"], "at": time.time()})
        return done
    sha = read(out / "package.json")["base"]
    path = out / "bases" / sha / "base_tests_final.json"
    rounds = int(cfg.get("flaky_repair_rounds", 2))
    # Rounds already spent (also across restarts) are on record with the base tests and in the
    # subtask exclusion file.
    spent = len(read(path, {}).get("flaky_after_validation") or [])
    excluded = sorted({t for r in read(path, {}).get("flaky_after_validation") or [] for t in r.get("tests", [])})
    misses_path = out / "validate-excluded-subtasks.json"
    misses_record = read(misses_path, {"subtasks": [], "rounds": []}) if misses_path.exists() else {"subtasks": [], "rounds": []}
    reruns_path = out / "validate-reruns.json"
    reruns = read(reruns_path, {"runs": []}) if reruns_path.exists() else {"runs": []}
    while True:
        value = _run_cce(repo, excluded)
        if value.get("status") != "validation_failed":
            return value
        # Transient: the environment sentinel failed in one of the two grader runs while the other
        # run's visible suite was clean (2026-11-15, ampproject/amphtml: 472 base tests failed on
        # the pristine tree in the oracle run and all passed in the empty run right after).
        transient = _one_sided_sentinel(value) and len(reruns["runs"]) < int(cfg.get("validate_rerun_rounds", 1))
        flaky = _sentinel_flakes(value) if spent < rounds else None
        drop: set[str] = set()
        cap = 0
        if flaky:
            base_tests = read(path)
            passing = set(base_tests["passing"])
            normal = {_normal(t): t for t in passing}
            drop = {normal[_normal(t)] for t in flaky if _normal(t) in normal}
            cap = max(10, int(float(cfg.get("flaky_repair_share", 0.02)) * len(passing)))
        if flaky and drop and len(set(excluded) | drop) <= cap:
            round_no = spent
            spent += 1
            base_tests["passing"] = sorted(passing - drop)
            base_tests["ignored"] = sorted(set(base_tests.get("ignored", [])) | drop)
            base_tests.setdefault("flaky_after_validation", []).append({"round": round_no + 1, "tests": sorted(drop), "at": time.time()})
            save(path, base_tests)
            excluded = sorted(set(excluded) | drop)
            # The failed verdict is kept aside first: if the process stops before the next round
            # finishes, the repository is validated again instead of keeping a stale verdict.
            (out / "validate.json").replace(out / f"validate-flaky-round-{round_no + 1}.json")
            package.run(repo, force=True)
            continue
        if transient:
            reruns["runs"].append({"round": len(reruns["runs"]) + 1, "at": time.time(), "flaky": len(flaky or []), "cap": cap,
                                   "reason": "environment sentinel failed in one grader run only"})
            save(reruns_path, reruns)
            (out / "validate.json").replace(out / f"validate-rerun-{len(reruns['runs'])}.json")
            continue
        if flaky:
            return record_stage(repo, "validate", {**{k: v for k, v in value.items() if k not in ("repo", "stage", "code_version", "finished_at")},
                                                   "flaky_repair": {"skipped": True, "flaky": len(flaky), "cap": cap}}) and read(out / "validate.json")
        misses = _oracle_misses(value, cfg) if len(misses_record["rounds"]) < int(cfg.get("oracle_repair_rounds", 1)) else None
        if not misses:
            return value
        misses_record["subtasks"] = sorted(set(misses_record["subtasks"]) | set(misses))
        misses_record["rounds"].append({"round": len(misses_record["rounds"]) + 1, "subtasks": misses,
                                        "oracle_reward": value.get("oracle_reward"), "n_subtasks": value.get("n_subtasks"), "at": time.time()})
        save(misses_path, misses_record)
        (out / "validate.json").replace(out / f"validate-oracle-round-{len(misses_record['rounds'])}.json")
        package.run(repo, force=True)


def _one_sided_sentinel(value: dict[str, Any]) -> bool:
    """The environment sentinel failed in exactly one grader run and the other run's visible suite was clean."""
    detail = value.get("detail") or {}
    runs = {k: detail.get(k) or {} for k in ("oracle", "empty")}
    failed = [k for k, r in runs.items() if str(r.get("error") or "").startswith("environment sentinel")]
    if len(failed) != 1:
        return False
    other = runs["empty" if failed[0] == "oracle" else "oracle"]
    reward = other.get("reward") or {}
    return bool(reward.get("visible_ok")) and not reward.get("n_regressions") and not other.get("regressions")


def _oracle_misses(value: dict[str, Any], cfg: dict[str, Any]) -> list[str] | None:
    """Subtasks the reference fix left unresolved, when that is the only failure and they are few."""
    if not str(value.get("reason") or "").startswith("oracle_reward="):
        return None
    oracle = (value.get("detail") or {}).get("oracle") or {}
    reward = oracle.get("reward") or {}
    if reward.get("grader_failed") or not reward.get("visible_ok") or reward.get("n_regressions") or oracle.get("regressions"):
        return None
    empty = value.get("empty_reward")
    if empty is None or empty >= 1.0:
        return None
    subtasks = oracle.get("subtasks") or {}
    misses = sorted(k for k, ok in subtasks.items() if not ok)
    cap = max(1, int(float(cfg.get("flaky_repair_share", 0.02)) * len(subtasks)))
    if not misses or len(misses) > cap or len(subtasks) - len(misses) < int(cfg.get("min_bugs_per_task", 4)):
        return None
    return misses


def _normal(test_id: str) -> str:
    """The grader's spelling of a test id (lone surrogates become replacement characters)."""
    try:
        test_id.encode("utf-8")
        return test_id
    except UnicodeEncodeError:
        return test_id.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def _run_cce(repo: str, excluded: list[str]) -> dict:
    import shlex

    from .. import dockerfile_run, images
    from ..cce import CCEError, CCEUnknown, Session

    cfg = config()
    out = repo_dir(repo)
    pkg = read(out / "package.json")
    task_dir = pathlib.Path(pkg["task_dir"])
    meta = tomllib.loads((task_dir / "task.toml").read_text())
    task = pkg["task"]
    container_repo = meta["metadata"]["container_repo"]
    dockerfile = task_dir / "tests" / "Dockerfile"
    base = dockerfile_run.base_image(dockerfile)
    name_digest = base.split("@")
    mirror = next((v for v in images.available().values() if v.get("docker_ref", "").split(":")[0] == name_digest[0].split(":")[0]
                   and v.get("docker_digest") == (name_digest[1] if len(name_digest) > 1 else None)), None)
    attempts_path = out / "validate-attempts.json"
    attempts = read(attempts_path, {"attempts": []}) if attempts_path.exists() else {"attempts": []}
    started = time.time()
    if mirror is None:
        return record_stage(repo, "validate", {"status": "validation_failed", "reason": f"base image not mirrored: {base}", "backend": "cce"}) and read(out / "validate.json")
    work = ROOT / "validate" / task
    work.mkdir(parents=True, exist_ok=True)
    collect = meta["verifier"]["collect"][0]["command"]
    verifier_timeout = int(meta["verifier"].get("timeout_sec", 12000))
    result: dict[str, Any] = {"backend": "cce", "base_image": base, "ccr_image": mirror["ccr_ref"]}
    try:
        with Session("validate", mirror["ccr_ref"], *session_size(repo), minutes=cfg.get("validate_session_minutes", 480), slot_pool="validate") as s:
            built = dockerfile_run.execute(s, dockerfile, task_dir / "tests", step_timeout=int(meta["environment"].get("build_timeout_sec", 14400)))
            result["build_steps"] = len(built["log"])
            save(work / "build-log.json", built["log"])
            exports = "".join(f"export {k}={shlex.quote(v)}; " for k, v in built["env"].items())
            offline = "unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy; "
            s.check(f"mkdir -p /logs/artifacts /logs/verifier", 60)
            s.put(task_dir / "solution" / "solve.sh", "/tmp/solve.sh")
            s.check(f"cd {shlex.quote(container_repo)} && {exports}bash /tmp/solve.sh && {collect}", 1800)
            oracle_patch = s.get_bytes("/logs/artifacts/model.patch")
            write_text(work / "oracle.patch", oracle_patch.decode("utf-8", "surrogateescape"))
            graded = {}
            for kind in ("oracle", "empty"):
                if kind == "empty":
                    s.check(": > /logs/artifacts/model.patch", 60)
                s.check("rm -rf /logs/verifier && mkdir -p /logs/verifier", 60)
                t = time.time()
                r = s.run(f"cd / && {exports}{offline}bash /tests/test.sh > /tmp/__grade.log 2>&1; rc=$?; tail -c 3000 /tmp/__grade.log; exit $rc", timeout=verifier_timeout + 600)
                files = _reward_files(s, kind)
                detail = files.get("eval.json") if isinstance(files.get("eval.json"), dict) else {}
                graded[kind] = {"rc": r["rc"], "reward": files.get("reward.json"), "seconds": round(time.time() - t, 1), "log_tail": (r["stdout"] + r["stderr"])[-2000:],
                                "subtasks": {x.get("subtask_id"): x.get("resolved") for x in detail.get("subtasks") or [] if isinstance(x, dict)},
                                "regressions": list(detail.get("regressions") or []), "error": detail.get("error")}
            result.update(graded)
    except CCEUnknown as error:
        note_session_lost(repo, str(error))
        attempts["attempts"].append({"at": time.time(), "kind": "cce_unknown", "error": str(error)[-500:]})
        save(attempts_path, attempts)
        return record_stage(repo, "validate", {"status": "validation_infra_error", "reason": "cce_unknown", "error": str(error)[-800:], **result,
                                               "wall_seconds": time.time() - started}) and read(out / "validate.json")
    except CCEError as error:
        # A Dockerfile step that fails in a fresh session: retried once (network), then final.
        attempts["attempts"].append({"at": time.time(), "kind": "build_failed", "error": str(error)[-500:]})
        save(attempts_path, attempts)
        failures = sum(1 for a in attempts["attempts"] if a["kind"] == "build_failed")
        status = "validation_failed" if failures >= 2 else "validation_infra_error"
        return record_stage(repo, "validate", {"status": status, "reason": "dockerfile_step_failed", "error": str(error)[-1500:], **result,
                                               "wall_seconds": time.time() - started}) and read(out / "validate.json")
    oracle_reward = (result["oracle"]["reward"] or {}).get("reward")
    empty_reward = (result["empty"]["reward"] or {}).get("reward")
    failed = [k for k in ("oracle", "empty") if (result[k]["reward"] or {}).get("grader_failed") or result[k]["reward"] is None]
    ok = oracle_reward == 1.0 and empty_reward is not None and empty_reward < 1.0 and not failed
    status = "validated" if ok else "validation_failed"
    reason = None if ok else ("grader_failed:" + ",".join(failed) if failed else f"oracle_reward={oracle_reward} empty_reward={empty_reward}")
    save(work / "result.json", result)
    return record_stage(repo, "validate", {"status": status, "reason": reason, "oracle_reward": oracle_reward, "empty_reward": empty_reward,
                                           "n_subtasks": pkg["n_subtasks"], "detail": {k: v for k, v in result.items() if k != "build_steps"},
                                           "flaky_excluded": excluded, "build_steps": result.get("build_steps"), "backend": "cce",
                                           "wall_seconds": time.time() - started}) and read(out / "validate.json")
