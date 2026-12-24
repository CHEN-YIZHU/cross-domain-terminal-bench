"""Run the real Harbor CLI. Require exact task coverage and reject infrastructure failures."""

import hashlib
import json
import os
import platform
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASKS = ["notebook-rebase", "settlement-desk"]


def command(args, outfile):
    print("+", *args, flush=True)
    with outfile.open("w", encoding="utf-8") as stream:
        p = subprocess.run(args, stdout=stream, stderr=subprocess.STDOUT, cwd=ROOT)
    if p.returncode:
        raise RuntimeError(f"exit {p.returncode}, see {outfile}")


def main():
    if sys.argv[1:]:
        raise SystemExit(
            "Configure via BENCH_BACKEND, BENCH_AGENT, BENCH_MODEL and BENCH_REPEATS. See README."
        )
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = ROOT / "runs" / timestamp
    out.mkdir(parents=True)
    backend = os.environ["BENCH_BACKEND"]
    providers = {"namespace": "harness.nsbox:Namespace", "docker": "docker"}
    cli_version = subprocess.check_output(["harbor", "--version"], text=True).strip()
    if cli_version != "0.31.0":
        raise SystemExit("Expected Harbor 0.31.0, got " + cli_version)
    model = os.getenv("BENCH_MODEL")
    agent = os.getenv("BENCH_AGENT")
    if agent in ("oracle", "nop") or (model and not agent):
        raise SystemExit("Use BENCH_AGENT for an evaluated agent distinct from oracle and nop.")
    focus = os.getenv("BENCH_EVAL_TASK")
    if focus and (not agent or focus not in TASKS):
        raise SystemExit("BENCH_EVAL_TASK requires a configured agent and a known task")
    n = int(os.getenv("BENCH_REPEATS", "2"))
    if agent and n < 2:
        raise SystemExit("At least two evaluated samples required.")
    cc = int(os.getenv("BENCH_CONCURRENCY", "2"))
    runs = [
        ("oracle", "oracle", 5, 1),
        ("nop", "nop", 1, 0),
        ("isolation", "harness.reviewer:NegativeControl", 1, 0),
    ]
    if agent:
        runs.append(("evaluated", agent, n, None))
    version = "unknown"
    if (ROOT / ".git").exists():
        version = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip()
    data = {
        "status": "running",
        "harbor": cli_version,
        "git": version,
        "backend": backend,
        "runtime": (
            "pinned-oci"
            if backend == "docker" or os.getenv("BENCH_IMAGE_ROOT")
            else "system-python"
        ),
        "host_python": platform.python_version(),
        "samples": [],
        "evaluated_tasks": [focus] if focus else TASKS,
        "audits": [],
        "frontier_status": "requested" if agent else "not configured",
        "task_files": {
            str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT / "tasks").rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts
        },
    }
    summary = out / "summary.json"

    def save():
        summary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    print("Run directory:", out, flush=True)
    save()
    try:
        command(["harbor", "lint", *["tasks/" + t for t in TASKS], "--json"], out / "lint.json")
        if json.loads((out / "lint.json").read_text()) != []:
            raise RuntimeError("unexpected lint findings")
        for f in ("guard.py", "cell.py", "test.sh"):
            if len({(ROOT / "tasks" / t / "tests" / f).read_bytes() for t in TASKS}) != 1:
                raise RuntimeError("shared protocol drift: " + f)
        for t in TASKS:
            path = out / (t + "-audit.json")
            command([sys.executable, "-I", "-B", "-S", "harness/audit.py", t], path)
            data["audits"].append(json.loads(path.read_text()))
            save()
        for job, name, reps, expected in runs:
            selected = focus if job == "evaluated" else None
            args = [
                "harbor",
                "run",
                "-p",
                "tasks/" + selected if selected else "tasks",
                "--env",
                providers[backend],
                "-a",
                name,
                "-k",
                str(reps),
                "-n",
                str(cc),
                "-r",
                "0",
                "-o",
                str(out.relative_to(ROOT)),
                "--job-name",
                job,
            ]
            if job == "evaluated" and model:
                args += ["-m", model]
            command(args, out / (job + ".log"))
            counts = Counter()
            failed = []
            for path in sorted((out / job).glob("*/result.json")):
                r = json.loads(path.read_text())
                t = r["task_name"]
                counts[t] += 1
                reward = ((r.get("verifier_result") or {}).get("rewards") or {}).get("reward")
                error = r.get("exception_info")
                details = r.get("agent_result") or {}
                scorepath = path.parent / "verifier" / "reward.txt"
                disk = scorepath.read_text().strip() if scorepath.is_file() else None
                valid = (
                    not error
                    and r.get("reward_valid") is True
                    and r.get("verifier_environment_mode") == "separate"
                    and type(reward) in (float, int)
                    and reward in (0, 1)
                    and disk == str(int(reward))
                )
                row = {
                    "task": t,
                    "job": job,
                    "trial": path.parent.name,
                    "reward": reward,
                    "valid": valid,
                    "agent_info": r["agent_info"],
                    "cost_usd": details.get("cost_usd"),
                    "input_tokens": details.get("n_input_tokens"),
                    "cache_read_tokens": details.get("n_cache_tokens"),
                    "output_tokens": details.get("n_output_tokens"),
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                    "error": error.get("exception_type") if error else None,
                }
                print(t, job, "reward", reward, "valid", valid, flush=True)
                data["samples"].append(row)
                if not valid or (expected is not None and reward != expected):
                    failed.append(path.parent.name)
            save()
            if counts != Counter({t: reps for t in ([selected] if selected else TASKS)}) or failed:
                raise RuntimeError(f"Bad trial set for {job}, counts {counts}, inspect {failed}")
        data["status"] = "ok"
        if agent == "harness.messages_agent:Terminal":
            data["frontier_status"] = "checking observed messages and artifacts"
            save()
            command([sys.executable, "-I", "-B", "-S", "harness/verify_records.py",
                     str(out.relative_to(ROOT))], out / "records.jsonl")
            data["frontier_status"] = "terminal traces and artifacts checked"
        elif agent:
            data["frontier_status"] = "agent runs recorded, verify selected model and costs"
    except BaseException as ex:
        data["status"] = "failed"
        data["failure"] = str(ex)
        raise
    finally:
        save()
        print("Summary:", summary, flush=True)


if __name__ == "__main__":
    main()
