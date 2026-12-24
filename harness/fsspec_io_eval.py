"""Run frozen, matched fsspec controls and frontier-agent trials."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess

from harness.messages_agent import V3_AGENT_BUDGET_SEC

ROOT = Path(__file__).resolve().parents[1]
TASK = ROOT / "tasks/fsspec-io-contracts"
MODELS = {"gpt-6.2-sol": "gpt-6.2-sol", "deepseek-v4.1-flash": "deepseek-v4.1-flash-1017"}
BACKEND = "harness.fsspec_io:OfflineRLE"
TERMINAL = "harness.fsspec_io:OfflineTerminal"
MINISWE = "harness.fsspec_miniswe:MiniSWE"


def read(path):
    return json.loads(path.read_text())


def fingerprint(profile):
    inputs = [p for p in TASK.rglob("*") if p.is_file() and "__pycache__" not in p.parts
              and "wheels" not in p.parts]
    inputs.extend(ROOT / name for name in (
        "harness/fsspec_io.py", "harness/fsspec_io_eval.py", "harness/messages_agent.py",
        "harness/v3/rle.py", "harness/v3/snapshot.py", "tools/rle/owned_session.py",
    ))
    if profile == "miniswe":
        inputs.extend(ROOT / name for name in ("harness/fsspec_miniswe.py", "harness/fsspec_mini_gateway.py"))
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(inputs)}


def parse_trial(path, expected_model):
    record = read(path)
    error = record.get("exception_info") or {}
    detail_path = path.parent / "verifier/details.json"
    detail = read(detail_path) if detail_path.is_file() else {}
    trace = path.parent / "agent/observable.jsonl"
    events = [json.loads(line) for line in trace.read_text().splitlines()] if trace.is_file() else []
    served = sorted({row["model"] for row in events if row["event"] == "assistant"})
    finished = any(row["event"] == "finish" for row in events)
    reward = ((record.get("verifier_result") or {}).get("rewards") or {}).get("reward")
    valid = (record.get("reward_valid") is True and not error
             and record.get("verifier_environment_mode") == "separate" and bool(detail)
             and reward in (0, 1) and int(reward) == detail["reward"])
    if expected_model:
        valid = valid and finished and served == [expected_model]
    return {"trial": path.parent.name, "valid": valid, "served_models": served,
            "reward": reward if valid else None, "exception": error.get("exception_type"),
            "started_at": record.get("started_at"), "finished_at": record.get("finished_at"),
            "agent_result": record.get("agent_result"), "details": detail if valid else {}}


def launch(out, name, agent, repeat, model=None):
    command = ["harbor", "run", "-p", str(TASK), "-e", BACKEND, "-a", agent,
               "-k", str(repeat), "-n", "1", "-r", "0", "-o", str(out), "--job-name", name]
    if model:
        command.extend(["-m", model])
    if agent == MINISWE:
        # Allow the Agent to record its own 12-hour termination before Harbor cleanup.
        command.extend(["--agent-timeout-multiplier", "24.1"])
    print("Starting", name, flush=True)
    with (out / (name + ".log")).open("w") as log:
        rc = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
    rows = [parse_trial(p, MODELS.get(model)) for p in sorted((out / name).glob("*/result.json"))]
    print(name, rc, [(row["reward"], row["exception"]) for row in rows], flush=True)
    return {"name": name, "exit": rc, "model": model, "trials": rows}


def control_work(out):
    specs = [("oracle", "oracle", 2, 1), ("nop", "nop", 1, 0),
             ("partial", "harness.fsspec_io:IncompleteControl", 1, 0)]
    jobs = []
    success = True
    for name, agent, count, reward in specs:
        job = launch(out, name, agent, count)
        jobs.append(job)
        rows = job["trials"]
        success &= len(rows) == count and all(row["valid"] and row["reward"] == reward for row in rows)
    return jobs, success


def model_work(out, terminal):
    def evaluate(model):
        rows = []
        attempts = []
        needed = 2
        for wave in range(3):
            job = launch(out, f"{model}-wave-{wave}", terminal, needed, model)
            attempts.append(job)
            rows.extend(row for row in job["trials"] if row["valid"])
            needed = 2 - len(rows)
            if not needed:
                break
        return attempts, len(rows) == 2

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(evaluate, MODELS))
    return [job for jobs, _ in results for job in jobs], all(complete for _, complete in results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("controls", "model"), required=True)
    parser.add_argument("--profile", choices=("pilot", "miniswe"), default="pilot")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prior-controls", type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    frozen = fingerprint(args.profile)
    if args.mode == "model":
        controls = read(args.prior_controls) if args.prior_controls else {}
        if (controls.get("mode") != "controls" or not controls.get("complete")
                or controls.get("profile", "pilot") != args.profile or controls.get("files") != frozen):
            raise SystemExit("A matching completed RLE control record is required")
    os.environ.update(BENCH_V3="1", BENCH_MAX_TOKENS="65536",
                      FSSPEC_IO_PROFILE=args.profile,
                      FSSPEC_IO_RECEIPTS=str(out / "session-receipts"))
    with (out / "lint.json").open("w") as log:
        subprocess.run(["harbor", "lint", str(TASK), "--json"], cwd=ROOT, stdout=log, check=True)
    if read(out / "lint.json"):
        raise SystemExit("Harbor found task lint issues")
    terminal = MINISWE if args.profile == "miniswe" else TERMINAL
    jobs, complete = control_work(out) if args.mode == "controls" else model_work(out, terminal)
    budget = {"turns": 64, "agent_wall_seconds": V3_AGENT_BUDGET_SEC,
              "response_max_tokens": 65536, "tool_timeout_seconds": 120}
    if args.profile == "miniswe":
        from harness.fsspec_miniswe import BASH_TIMEOUT, MAX_TOKENS, STEPS, WALL
        budget.update(turns=STEPS, agent_wall_seconds=WALL, response_max_tokens=MAX_TOKENS,
                      tool_timeout_seconds=BASH_TIMEOUT, sdk_retries=0)
    summary = {"mode": args.mode, "profile": args.profile, "complete": complete,
               "files": frozen, "jobs": jobs, "budget": budget}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return 0 if complete else 2


if __name__ == "__main__":
    sys_exit = main()
    raise SystemExit(sys_exit)
