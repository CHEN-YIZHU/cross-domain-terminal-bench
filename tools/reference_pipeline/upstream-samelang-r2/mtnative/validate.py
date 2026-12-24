"""Validate: replay the packaged tests/Dockerfile from the base image in a fresh CCE session, then
grade like Harbor does: solution/solve.sh + the [[verifier.collect]] command, tests/test.sh with the
oracle patch (reward must be 1.0) and with an empty patch (reward must be below 1.0). The verifier
keeps the network (construction-pipeline rule of 2026-11-13); only the agent phase is offline."""
from __future__ import annotations

import pathlib
import shlex
import time
import tomllib
from typing import Any

from paperpipe.cce import CCEError, CCEUnknown

from .common import read, save, target_dir
from .dockerfile import execute
from .images import pub_ref
from .session import open_session



def _json(s, path: str) -> Any:
    try:
        return s.get_json(path)
    except Exception:  # noqa: BLE001
        return None


def run(spec: dict[str, Any], force: bool = False) -> dict[str, Any]:
    tid = spec["tid"]
    out = target_dir(tid) / "validate.json"
    done = read(out, {})
    if done.get("status") in ("validated", "validation_failed") and not force:
        return done
    pkg = read(target_dir(tid) / "package.json")
    task_dir = pathlib.Path(pkg["task_dir"])
    meta = tomllib.loads((task_dir / "task.toml").read_text())
    workdir = meta["metadata"]["container_repo"]
    collect = meta["verifier"]["collect"][0]["command"]
    verifier_timeout = int(meta["verifier"].get("timeout_sec", 12000))
    started = time.time()
    result: dict[str, Any] = {"task": pkg["task"], "image": pkg["image"]}

    def finish(value: dict[str, Any]) -> dict[str, Any]:
        value = {**result, **value, "tid": tid, "seconds": round(time.time() - started, 1)}
        save(out, value)
        return value

    if pkg.get("mirrored_from"):
        # The base is the batch's CCR2 copy of the target image: the replay starts from that copy.
        if pkg["mirrored_from"] != spec["image"] or not pkg.get("image_ref"):
            return finish({"status": "validation_failed", "reason": "packaged base image is not a copy of the target image"})
        session_image = pkg["image_ref"].replace("-pub.", "-vpc.", 1)
    else:
        if pkg["image"].split("@")[0] != pub_ref(spec["image"]):
            return finish({"status": "validation_failed", "reason": "packaged base image does not match the target image"})
        session_image = spec["image"]
    result["session_image"] = session_image
    for attempt in range(2):
        try:
            with open_session("validate", session_image, "validate", minutes=600) as s:
                built = execute(s, task_dir / "tests" / "Dockerfile", task_dir / "tests", step_timeout=7200)
                result["build_steps"] = len(built["log"])
                save(target_dir(tid) / "validate-build-log.json", built["log"])
                exports = "".join(f"export {k}={shlex.quote(v)}; " for k, v in built["env"].items())
                state = s.run(f"cd {shlex.quote(workdir)} && git tag --list baseline && git status --porcelain | head -5", 120)
                result["layout"] = state["stdout"].strip()[:300]
                if "baseline" not in state["stdout"].split():
                    return finish({"status": "validation_failed", "reason": "no baseline tag after the Dockerfile replay"})
                s.check("mkdir -p /logs/artifacts /logs/verifier", 60)
                s.put(task_dir / "solution" / "solve.sh", "/tmp/solve.sh")
                s.check(f"cd {shlex.quote(workdir)} && {exports}bash /tmp/solve.sh && git reset -q && git add -f .swesweep_oracle && git diff --cached --binary baseline > /logs/artifacts/model.patch", 1800)
                graded = {}
                for kind in ("oracle", "empty"):
                    if kind == "empty":
                        s.check(": > /logs/artifacts/model.patch", 60)
                    s.check("rm -rf /logs/verifier && mkdir -p /logs/verifier", 60)
                    t = time.time()
                    r = s.run(f"cd / && {exports}bash /tests/test.sh > /tmp/__grade.log 2>&1; rc=$?; tail -c 3000 /tmp/__grade.log; exit $rc",
                              timeout=verifier_timeout + 600)
                    reward = _json(s, "/logs/verifier/reward.json")
                    detail = _json(s, "/logs/verifier/eval.json") or {}
                    graded[kind] = {"rc": r["rc"], "reward": reward, "seconds": round(time.time() - t, 1), "log_tail": (r["stdout"] + r["stderr"])[-2000:],
                                    "subtasks": {x.get("subtask_id"): x.get("resolved") for x in detail.get("subtasks") or [] if isinstance(x, dict)},
                                    "regressions": list(detail.get("regressions") or [])[:20], "error": detail.get("error")}
                result.update(graded)
                break
        except CCEUnknown as error:
            if attempt == 0:
                time.sleep(5)
                continue
            return finish({"status": "validation_infra_error", "reason": "cce_unknown", "error": str(error)[-800:]})
        except CCEError as error:
            return finish({"status": "validation_failed", "reason": "dockerfile replay or grading step failed", "error": str(error)[-1500:]})
    oracle = (result["oracle"]["reward"] or {}).get("reward")
    empty = (result["empty"]["reward"] or {}).get("reward")
    failed = [k for k in ("oracle", "empty") if result[k]["reward"] is None or (result[k]["reward"] or {}).get("grader_failed")]
    ok = oracle == 1.0 and empty is not None and empty < 1.0 and not failed
    return finish({"status": "validated" if ok else "validation_failed", "oracle_reward": oracle, "empty_reward": empty,
                   "reason": None if ok else ("grader_failed:" + ",".join(failed) if failed else f"oracle_reward={oracle} empty_reward={empty}")})
