"""Run Harbor controls or the matched frontier-model matrix."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess

from harness.messages_agent import V3_AGENT_BUDGET_SEC
from harness.v3.prepare import stage

ROOT = Path(__file__).resolve().parents[2]
TASKS = ["fsspec-cache-recovery", "nicer-crab-timing"]
MODEL_CELLS = ("gpt", "ds1017")
BACKENDS = {"rle": "harness.v3.rle:RLE", "docker": "docker"}


def run_harbor(out, backend, name, task, agent, repeats, model=None):
    command = ["harbor", "run", "-p", "tasks/" + task,
               "--env", BACKENDS[backend], "-a", agent, "-k", str(repeats),
               "-n", "1", "-r", "0", "-o", str(out), "--job-name", name]
    if model:
        command.extend(["-m", model])
    print("Starting", name, flush=True)
    with (out / (name + ".log")).open("w") as log:
        status = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
    rows = []
    for path in sorted((out / name).glob("*/result.json")):
        record = json.loads(path.read_text())
        scorepath = path.parent / "verifier/reward.txt"
        apparent = ((record.get("verifier_result") or {}).get("rewards") or {}).get("reward")
        agent_result = record.get("agent_result") or {}
        exception = (record.get("exception_info") or {}).get("exception_type")
        valid = (
            exception is None and record.get("verifier_environment_mode") == "separate"
            and record.get("reward_valid") is True and apparent in (0, 1)
            and scorepath.exists() and scorepath.read_text().strip() == str(int(apparent))
        )
        rows.append({
            "job": name, "task": task, "trial": path.parent.name, "model_request": model,
            "valid": valid, "reward": apparent if valid else None, "exception": exception,
            "started_at": record.get("started_at"), "finished_at": record.get("finished_at"),
            "agent_result": agent_result,
        })
    print("Finished", name, status, [(r["reward"], r["exception"]) for r in rows], flush=True)
    return status, rows


def fingerprint():
    files = ["run.sh", "requirements.txt", "harness/messages_agent.py", "harness/v3/launch.py",
             "harness/v3/prepare.py", "harness/v3/offline_probe.sh", "harness/v3/rle.py", "harness/v3/snapshot.py",
             "harness/v3/wheels.json", "tools/rle/owned_session.py"]
    for task in TASKS:
        files.extend(str(p.relative_to(ROOT)) for p in (ROOT / "tasks" / task).rglob("*")
                     if p.is_file() and "wheels" not in p.parts and "__pycache__" not in p.parts)
    return {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in sorted(files)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["controls", "model"], default="controls")
    parser.add_argument("--task", choices=TASKS, action="append")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--model", choices=MODEL_CELLS, action="append")
    parser.add_argument("--agent", default="harness.messages_agent:Terminal")
    parser.add_argument("--attempt-label", default="primary")
    args = parser.parse_args()
    backend = os.getenv("BENCH_BACKEND", "docker")
    if backend not in BACKENDS:
        raise SystemExit("V3 uses docker or rle; use the original repository for the legacy baseline")
    if args.mode == "model" and args.repeats < 2:
        parser.error("the matched matrix requires at least two attempts per cell")
    if args.concurrency < 1 or not args.attempt_label.replace("-", "").isalnum():
        parser.error("invalid concurrency or attempt label")
    wheels = Path(os.getenv("V3_WHEELS", ROOT / "vendor/v3-wheels")).resolve()
    os.environ["V3_WHEELS"] = str(wheels)
    stage(wheels, online=False)
    if backend == "docker":
        subprocess.run(["python3", "-m", "harness.v3.prepare", "--for-docker"], cwd=ROOT, check=True)
    os.environ.update(BENCH_V3="1", BENCH_MAX_TOKENS="65536")
    timestr = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = (args.out or ROOT / "runs" / ("v3-" + timestr)).resolve()
    out.mkdir(parents=True, exist_ok=False)
    tasks = args.task or TASKS
    spec = fingerprint()
    jobs = []
    rle_resources = {
        "cpus": float(os.getenv("V3_RLE_CPU_REQUEST", "1")),
        "memory_mb": int(os.getenv("V3_RLE_MEMORY_REQUEST_MB", "4096")),
        "cpus_limit": float(os.getenv("V3_RLE_CPU_LIMIT", "4")),
        "memory_mb_limit": int(os.getenv("V3_RLE_MEMORY_LIMIT_MB", "16384")),
    } if backend == "rle" else None
    if args.mode == "controls":
        for task in tasks:
            for name, repeat, reward, agent in [
                ("oracle", 2, 1, "oracle"), ("nop", 1, 0, "nop"),
                ("audit", 1, 0, "harness.v3.controls:Control"),
            ]:
                jobs.append((f"{task}-{name}", task, agent, repeat, None, reward))
    else:
        freeze = json.loads((ROOT / "research/v3/FREEZE.json").read_text())
        if spec != freeze["files"]:
            raise RuntimeError("task/runtime content differs from the preregistered freeze")
        if backend == "rle" and freeze.get("rle_resources") != rle_resources:
            raise RuntimeError("RLE resources differ from the preregistered freeze")
        models = {"gpt": freeze["models"]["gpt"], "ds1017": freeze["models"]["ds1017"]["request"]}
        for task in tasks:
            for model in args.model or MODEL_CELLS:
                jobs.append((f"{task}-{model}-{args.attempt_label}", task, args.agent,
                             args.repeats, models[model], None))
    data = {"backend": backend, "manifest": spec, "mode": args.mode, "jobs": [],
            "budget": {"turns": 64, "wall_seconds": V3_AGENT_BUDGET_SEC, "harbor_wall_seconds": 1800, "response_max_tokens": 65536,
                       "tool_timeout_seconds": 120}}
    summary = out / "summary.json"

    def save():
        summary.write_text(json.dumps(data, indent=2) + "\n")

    if rle_resources is not None:
        data["rle_resources"] = rle_resources
    save()
    lint = subprocess.run(["harbor", "lint", *["tasks/" + t for t in tasks], "--json"],
                          capture_output=True, cwd=ROOT, check=True)
    (out / "lint.json").write_bytes(lint.stdout)
    if json.loads(lint.stdout) != []:
        raise RuntimeError("Harbor lint findings; see " + str(out / "lint.json"))
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(run_harbor, out, backend, *job[:-1]) for job in jobs]
        for job, future in zip(jobs, futures):
            status, rows = future.result()
            _, _, _, repeat, _, expected = job
            ok = status == 0 and len(rows) == repeat and all(
                r["valid"] and (expected is None or r["reward"] == expected) for r in rows
            )
            data["jobs"].append({"name": job[0], "exit": status, "passed_gate": ok, "trials": rows})
            save()
    data["complete"] = all(job["passed_gate"] for job in data["jobs"])
    save()
    print("Summary", summary, Counter(row["valid"] for job in data["jobs"] for row in job["trials"]))
    if not data["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
